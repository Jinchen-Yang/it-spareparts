"""真实 PostgreSQL 下的目录增量/全量独立进度契约。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from time import monotonic

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text

from app.catalog_import_models import CatalogImportRun, CatalogImportState, CatalogPartLink
from app.models import PN, SKU, AgentJob, StockTxn, now_utc
from app.services import catalog_import
from app.services.catalog_mirror import lock_mirror
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog
from tests.conftest import ALEMBIC_CONFIG
from tests.test_catalog_delivery import SlowBody
from tests.test_catalog_import import ListProvider, envelope, import_settings, item, state_of

pytestmark = pytest.mark.postgres


def test_scheduled_tick_reads_new_tail_while_full_scan_continues(postgres_database):
    now = now_utc()
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="full-july", incremental_cursor="tail-november",
            updated_at=now, full_pass_started_at=now - timedelta(minutes=1),
            full_generation=1,
        ))
    provider = ListProvider([
        envelope([item(900, "NEW-DECEMBER")], next_cursor="tail-december"),
        envelope([item(100, "OLD-JULY")], has_more=True, next_cursor="full-august"),
    ])
    result = catalog_import.run_scheduled_import(
        postgres_database.sessions, import_settings(catalog_import_pages_per_tick=1),
        provider=provider,
    )
    assert result["incremental"]["pages"] == result["full"]["pages"] == 1
    assert provider.requests == [("tail-november", 200), ("full-july", 200)]
    state = state_of(postgres_database)
    assert (state.incremental_cursor, state.cursor) == ("tail-december", "full-august")
    assert state.last_full_pass_completed_at is None
    with postgres_database.sessions() as session:
        assert set(session.scalars(select(CatalogPartLink.part_id))) == {100, 900}
        runs = list(session.scalars(select(CatalogImportRun)))
        assert sorted((run.mode, run.pages, run.created_count) for run in runs) == [
            ("full", 1, 1), ("incremental", 1, 1),
        ]


def test_cold_tick_initializes_both_lanes_without_skipping(postgres_database):
    provider = ListProvider([
        envelope([item(1, "COLD-FIRST")], has_more=True, next_cursor="first-page"),
        envelope([item(1, "COLD-FIRST")], has_more=True, next_cursor="first-page"),
    ])
    settings = import_settings(
        catalog_import_pages_per_tick=1, catalog_import_incremental_pages_per_tick=1,
    )
    catalog_import.run_scheduled_import(postgres_database.sessions, settings, provider=provider)
    assert provider.requests == [(None, 200), (None, 200)]
    state = state_of(postgres_database)
    assert (state.incremental_cursor, state.cursor) == ("first-page", "first-page")
    assert state.last_full_pass_completed_at is None
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 0
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 0


def test_empty_incremental_page_does_not_advance_or_finish_full(postgres_database):
    started = now_utc()
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="full-july", incremental_cursor="tail-december",
            updated_at=started, full_pass_started_at=started, full_generation=1,
        ))
    result = catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=ListProvider(), mode="incremental",
    )
    state = state_of(postgres_database)
    assert result["pages"] == 1
    assert (state.incremental_cursor, state.cursor) == ("tail-december", "full-july")
    assert state.updated_at == started and state.last_full_pass_completed_at is None


def test_periodic_full_reset_preserves_incremental_tail(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="old-full-tail", incremental_cursor="fresh-tail",
            updated_at=now_utc(), full_pass_started_at=now_utc() - timedelta(hours=26),
            last_full_pass_completed_at=now_utc() - timedelta(hours=25), full_generation=1,
        ))
    provider = ListProvider([
        envelope([item(1, "RESCAN-FIRST")], has_more=True, next_cursor="rescan-page"),
    ])
    catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=provider, max_pages=1,
    )
    assert provider.requests == [(None, 200)]
    state = state_of(postgres_database)
    assert (state.incremental_cursor, state.cursor, state.full_generation) == (
        "fresh-tail", "rescan-page", 2,
    )


def test_incremental_failure_still_allows_full_budget(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="full-old", incremental_cursor="tail-new",
            updated_at=now_utc(), full_pass_started_at=now_utc(), full_generation=1,
        ))

    class Provider:
        def list_parts(self, cursor, limit):
            if cursor == "tail-new":
                raise CatalogUnavailable("上游整目录列举暂不可用")
            assert cursor == "full-old"
            return envelope([item(1, "RECOVER-FULL")], next_cursor="full-end")

    result = catalog_import.run_scheduled_import(
        postgres_database.sessions, import_settings(), provider=Provider(),
    )
    assert result["incremental"]["status"] == "failed"
    assert result["full"]["created_count"] == 1
    state = state_of(postgres_database)
    assert state.incremental_cursor == "tail-new" and state.cursor == "full-end"
    assert state.last_full_pass_completed_at is not None


def test_old_full_page_cannot_apply_after_generation_restarts(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor=None, incremental_cursor="tail",
            updated_at=now_utc(), full_pass_started_at=now_utc(), full_generation=1,
        ))

    class Provider:
        def list_parts(self, cursor, limit):
            assert cursor is None
            with postgres_database.sessions.begin() as session:
                state = session.get(CatalogImportState, "itsp")
                state.full_generation = 2
                state.full_pass_started_at = now_utc()
            return envelope([item(1, "STALE-GENERATION")], next_cursor="old-last")

    result = catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=Provider(), mode="full",
    )
    assert result["pages"] == 0
    state = state_of(postgres_database)
    assert state.cursor is None and state.full_generation == 2
    assert state.last_full_pass_completed_at is None
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(CatalogPartLink)) == 0


def test_watermark_migration_preserves_paused_and_completed_positions(postgres_database):
    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        command.downgrade(config, "0034_xgj_open_inventory")
        connection.execute(text("""
            INSERT INTO catalog_import_state
            (source_namespace,cursor,updated_at,full_pass_started_at,last_full_pass_completed_at)
            VALUES ('paused','july-page',now(),now(),NULL),
                   ('complete','november-tail',now(),now()-interval '2h',now()-interval '1h'),
                   ('cold',NULL,now(),NULL,NULL)
        """))
        connection.commit()
        command.upgrade(config, "head")
        positions = connection.execute(text("""
            SELECT source_namespace,cursor,incremental_cursor,full_generation
            FROM catalog_import_state ORDER BY source_namespace
        """)).all()
        assert positions == [
            ("cold", None, None, 0), ("complete", "november-tail", "november-tail", 0),
            ("paused", "july-page", "july-page", 0),
        ]
        connection.execute(text("""
            UPDATE catalog_import_state SET incremental_cursor='december-tail'
            WHERE source_namespace='paused'
        """))
        connection.commit()
        command.downgrade(config, "0034_xgj_open_inventory")
        assert connection.scalar(text("""
            SELECT cursor FROM catalog_import_state WHERE source_namespace='paused'
        """)) == "july-page"  # 旧 worker 从全扫续点重放，不跳到增量尾点。
        connection.commit()
        command.upgrade(config, "head")
        connection.commit()


def test_list_deadline_cancels_continuous_stream(monkeypatch):
    monkeypatch.setattr("app.services.itsp_catalog._LIST_DEADLINE_SECONDS", 0.04)
    provider = ItspCatalog(
        "https://catalog.example.test/api/integrations/resale/parts", "synthetic-token",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowBody())),
    )
    started = monotonic()
    with pytest.raises(CatalogUnavailable):
        provider.list_parts(None, 200)
    assert monotonic() - started < 1


def test_full_and_incremental_concurrent_pages_preserve_newer_source(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="old-page", incremental_cursor="new-page",
            updated_at=now_utc(), full_pass_started_at=now_utc(), full_generation=1,
        ))
    reads = Barrier(2)
    applied = Event()

    class Provider:
        def list_parts(self, cursor, limit):
            reads.wait(timeout=10)  # 两路取数均在事务锁外。
            if cursor == "old-page":
                assert applied.wait(timeout=10)
                return envelope([item(77, "CONCURRENT")], next_cursor="full-end")
            assert cursor == "new-page"
            return envelope([
                item(77, "CONCURRENT", description="最新源资料", updatedAt="2026-12-01T00:00:00Z"),
            ], next_cursor="new-tail")

    def run(mode):
        try:
            return catalog_import.run_import(
                postgres_database.sessions, import_settings(), provider=Provider(), mode=mode,
            )
        finally:
            if mode == "incremental":
                applied.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        full = pool.submit(run, "full")
        incremental = pool.submit(run, "incremental")
        assert incremental.result(timeout=15)["created_count"] == 1
        assert full.result(timeout=15)["unchanged_count"] == 1
    state = state_of(postgres_database)
    assert (state.cursor, state.incremental_cursor) == ("full-end", "new-tail")
    with postgres_database.sessions() as session:
        link = session.get(CatalogPartLink, ("itsp", 77))
        assert link.upstream_updated_at.isoformat() == "2026-12-01T00:00:00+00:00"


def test_scheduled_lanes_have_separate_bounded_lock_waits(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="full", incremental_cursor="tail",
            updated_at=now_utc(), full_pass_started_at=now_utc(), full_generation=1,
        ))
    provider = ListProvider()
    with postgres_database.sessions.begin() as holder:
        lock_mirror(holder)
        started = monotonic()
        result = catalog_import.run_scheduled_import(
            postgres_database.sessions, import_settings(catalog_import_lane_seconds=1),
            provider=provider,
        )
        elapsed = monotonic() - started
    assert result["incremental"]["status"] == result["full"]["status"] == "failed"
    assert 1.5 < elapsed < 4
    assert provider.requests == []
    state = state_of(postgres_database)
    assert (state.cursor, state.incremental_cursor) == ("full", "tail")


def test_explicit_full_dry_run_starts_new_sweep_without_mutating_state(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="completed-full-tail", incremental_cursor="fresh-tail",
            updated_at=now_utc(), full_pass_started_at=now_utc() - timedelta(hours=2),
            last_full_pass_completed_at=now_utc() - timedelta(hours=1), full_generation=4,
        ))
    provider = ListProvider([
        envelope([item(1, "DRY-NEW-FULL")], next_cursor="dry-tail"),
    ])
    result = catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=provider,
        mode="full", dry_run=True,
    )
    assert result["mode"] == "full" and result["items_count"] == 1
    assert provider.requests == [(None, 200)]
    state = state_of(postgres_database)
    assert (state.cursor, state.incremental_cursor, state.full_generation) == (
        "completed-full-tail", "fresh-tail", 4,
    )


@pytest.mark.parametrize("mode", ["full", "incremental"])
def test_committed_page_stats_survive_later_network_failure(postgres_database, mode):
    with postgres_database.sessions.begin() as session:
        session.add(CatalogImportState(
            source_namespace="itsp", cursor="full-start", incremental_cursor="incremental-start",
            updated_at=now_utc(), full_pass_started_at=now_utc(), full_generation=1,
        ))

    class Provider:
        calls = 0

        def list_parts(self, cursor, limit):
            self.calls += 1
            if self.calls == 2:
                raise CatalogUnavailable("上游整目录列举暂不可用")
            return envelope([item(1, "FIRST-COMMITTED")], has_more=True, next_cursor="first")

    result = catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=Provider(), mode=mode,
    )
    assert (result["status"], result["pages"], result["created_count"]) == ("failed", 1, 1)
    with postgres_database.sessions() as session:
        run = session.scalar(select(CatalogImportRun))
        assert (run.status, run.pages, run.created_count) == ("failed", 1, 1)
        state = session.get(CatalogImportState, "itsp")
        assert state.last_full_pass_completed_at is None
        assert (state.cursor, state.incremental_cursor) == (
            ("first", "incremental-start") if mode == "full" else ("full-start", "first")
        )


def test_slow_network_does_not_consume_other_lane_budget(postgres_database, monkeypatch):
    monkeypatch.setattr("app.services.itsp_catalog._LIST_DEADLINE_SECONDS", 0.04)
    provider = ItspCatalog(
        "https://catalog.example.test/api/integrations/resale/parts", "synthetic-token",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowBody())),
    )
    started = monotonic()
    result = catalog_import.run_scheduled_import(
        postgres_database.sessions, import_settings(catalog_import_lane_seconds=1),
        provider=provider,
    )
    assert result["incremental"]["status"] == result["full"]["status"] == "failed"
    assert monotonic() - started < 2
    state = state_of(postgres_database)
    assert state.incremental_cursor is None and state.cursor is None
    assert state.last_full_pass_completed_at is None


def test_page_deadline_rolls_back_products_and_watermark_together(postgres_database):
    with postgres_database.engine.begin() as connection:
        connection.execute(text("""
            CREATE FUNCTION slow_catalog_link() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_sleep(2); RETURN NEW; END $$
        """))
        connection.execute(text("""
            CREATE TRIGGER slow_catalog_link BEFORE INSERT ON catalog_part_link
            FOR EACH ROW EXECUTE FUNCTION slow_catalog_link()
        """))
    provider = ListProvider([
        envelope([item(1, "TIMEOUT-ROLLBACK")], next_cursor="never-commit"),
    ])
    result = catalog_import.run_import(
        postgres_database.sessions, import_settings(), provider=provider,
        mode="full", max_seconds=0.5,
    )
    assert result["status"] == "failed" and result["pages"] == 0
    assert result["created_count"] == 0
    with postgres_database.sessions() as session:
        for model in (PN, SKU, CatalogPartLink):
            assert session.scalar(select(func.count()).select_from(model)) == 0
        state = session.get(CatalogImportState, "itsp")
        assert state.cursor is None and state.incremental_cursor is None
        assert state.last_full_pass_completed_at is None
