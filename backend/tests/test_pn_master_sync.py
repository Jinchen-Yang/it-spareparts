"""PN 主数据增量同步：重叠窗口、版本去重、只处理 active link、墓碑计数。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import Settings
from app.models import PN, CatalogPartLink, now_utc
from app.pn_master_models import PnMasterSyncState
from app.services.catalog import refresh_catalog
from app.services.itsp_pn_master import PnMasterBadRequest, PnMasterUnavailable
from app.services.pn_master_sync import SYNC_LOCK_KEY, run_sync

pytestmark = pytest.mark.postgres


def settings_for(postgres_settings, *, overlap=600, write_through=False):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        pn_master_sync_overlap_seconds=overlap,
        pn_master_write_through=write_through,
    )


def create_product(
    database,
    users,
    *,
    part_id,
    version="2026-10-23T00:00:00+00:00",
    link_status="active",
    brand="旧品牌",
    summary="",
    with_link=True,
):
    suffix = uuid4().hex[:8]
    pn_norm = f"SYNC-{suffix}"
    snapshot = {
        "status": "exact",
        "part_id": part_id,
        "pn": pn_norm,
        "pn_master_version": version,
        "fields": {"brand": brand},
        "sales_record_count": 7,
    }
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm=pn_norm,
            pn_display=pn_norm,
            created_by=users["admin"].id,
            summary=summary,
            itsp_snapshot=snapshot,
        )
        session.add(pn)
        session.flush()
        if with_link:
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=part_id,
                    pn_id=pn.id,
                    pn_std=pn_norm,
                    status=link_status,
                    upstream_updated_at=datetime.fromisoformat(version)
                    if version
                    else datetime(2026, 10, 23, tzinfo=UTC),
                    last_seen_at=now_utc(),
                )
            )
        refresh_catalog(session, pn)
        return pn.id, pn_norm, pn.catalog_revision


_UNSET = object()


def detail(
    part_id,
    version,
    *,
    pn_std="SYNC",
    brand="新品牌",
    summary=_UNSET,
    description="新描述",
):
    fields = {
        "description": description,
        "brand": brand,
        "manufacturer": "新华三",
        "category_major": "网络设备",
        "category_minor": "交换机",
    }
    if summary is not _UNSET:
        fields["summary"] = summary
    return {
        "part_id": part_id,
        "pn_std": pn_std,
        "status": "active",
        "merged_into_id": None,
        "version": version,
        "fields": fields,
        "specs": {"capacity": {"value": "16 GB", "unit": None, "source": "manual"}},
    }


def change(part_id, version, status="active"):
    return {
        "part_id": part_id,
        "pn_std": f"PN-{part_id}",
        "status": status,
        "merged_into_id": None,
        "version": version,
    }


def page(items, cursor="cursor-1", has_more=False):
    return {"items": items, "has_more": has_more, "next_cursor": cursor if items else None}


class FakeProvider:
    def __init__(self, pages, details=None, missing=None, error=None):
        self.pages = list(pages)
        self.details = details or {}
        self.missing = list(missing or [])
        self.error = error
        self.change_calls = []
        self.batch_calls = []

    def changes(self, after=None, limit=500, *, since=None, actor_user):
        self.change_calls.append((after, since))
        if self.error is not None:
            raise self.error
        index = min(len(self.change_calls) - 1, len(self.pages) - 1)
        return self.pages[index]

    def batch_get(self, part_ids, *, actor_user):
        self.batch_calls.append(list(part_ids))
        return {
            "items": [self.details[part_id] for part_id in part_ids if part_id in self.details],
            "missing": [part_id for part_id in part_ids if part_id not in self.details]
            + self.missing,
        }


def state(database):
    with database.sessions() as session:
        return session.get(PnMasterSyncState, 1)


def test_first_run_full_pagination_updates_only_linked_active_parts(
    postgres_settings, postgres_database, users
):
    pn1, _, revision1 = create_product(postgres_database, users, part_id=101)
    pn2, _, _ = create_product(postgres_database, users, part_id=102, link_status="merged")
    provider = FakeProvider(
        [
            page(
                [
                    change(102, "2026-10-24T07:58:00+00:00", status="merged"),
                    change(999, "2026-10-24T07:59:00+00:00"),
                ],
                cursor="cursor-1",
                has_more=True,
            ),
            page(
                [change(101, "2026-10-24T08:00:00+00:00")],
                cursor="cursor-2",
                has_more=False,
            ),
        ],
        details={101: detail(101, "2026-10-24T08:00:00+00:00", pn_std="SYNC")},
    )
    result = run_sync(
        postgres_database.sessions, settings_for(postgres_settings), provider=provider
    )
    assert result["status"] == "completed"
    assert result["pages"] == 2
    assert result["updated"] == 1
    assert result["merged"] == 1
    assert result["unlinked"] == 1
    assert provider.change_calls == [(None, None), ("cursor-1", None)]
    assert provider.batch_calls == [[101]]
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn1)
        assert pn.brand == "新品牌"
        assert pn.summary == "新描述"
        assert pn.specs == {"容量": "16 GB"}
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-24T08:00:00+00:00"
        assert pn.itsp_snapshot["sales_record_count"] == 7
        assert pn.catalog_revision > revision1
        merged_pn = session.get(PN, pn2)
        assert merged_pn.itsp_snapshot["pn_master_version"] == "2026-10-23T00:00:00+00:00"
    saved = state(postgres_database)
    assert saved.cursor == "cursor-2"
    assert saved.cursor_updated_at == datetime(2026, 10, 24, 8, 0, tzinfo=UTC)
    assert saved.last_error is None


def test_overlap_window_rereads_but_version_dedup_skips(
    postgres_settings, postgres_database, users
):
    pn_id, pn_std, revision = create_product(postgres_database, users, part_id=201)
    page_data = page([change(201, "2026-10-24T08:00:00+00:00")], cursor="cursor-overlap")
    first = FakeProvider([page_data], details={201: detail(201, "2026-10-24T08:00:00+00:00")})
    result = run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=first)
    assert result["updated"] == 1
    assert first.change_calls == [(None, None)]

    second = FakeProvider([page_data], details={201: detail(201, "2026-10-24T08:00:00+00:00")})
    result = run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=second)
    assert result["status"] == "completed"
    assert result["updated"] == 0
    assert result["unchanged"] == 1
    assert second.change_calls == [(None, "2026-10-24T07:50:00+00:00")]
    assert second.batch_calls == []
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "新品牌"
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-24T08:00:00+00:00"


def test_version_unchanged_is_skipped_before_batch_get(postgres_settings, postgres_database, users):
    pn_id, _, revision = create_product(
        postgres_database, users, part_id=301, version="2026-10-23T00:00:00+00:00"
    )
    provider = FakeProvider(
        [page([change(301, "2026-10-23T00:00:00+00:00")])],
        details={301: detail(301, "2026-10-23T00:00:00+00:00")},
    )
    result = run_sync(
        postgres_database.sessions, settings_for(postgres_settings), provider=provider
    )
    assert result["updated"] == 0
    assert result["unchanged"] == 1
    assert provider.batch_calls == []
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-23T00:00:00+00:00"
        assert pn.brand == "旧品牌"
        assert pn.catalog_revision == revision


def test_missing_detail_and_merged_only_page(postgres_settings, postgres_database, users):
    create_product(postgres_database, users, part_id=401)
    provider = FakeProvider(
        [
            page(
                [
                    change(401, "2026-10-24T08:00:00+00:00"),
                    change(402, "2026-10-24T09:00:00+00:00", status="merged"),
                ]
            )
        ],
        details={},
    )
    result = run_sync(
        postgres_database.sessions, settings_for(postgres_settings), provider=provider
    )
    assert result["updated"] == 0
    assert result["missing"] == 1
    assert result["merged"] == 1
    assert provider.batch_calls == [[401]]


def test_failure_keeps_cursor_and_records_safe_error(postgres_settings, postgres_database, users):
    provider = FakeProvider(
        [page([])],
        error=PnMasterUnavailable("主数据服务暂不可用"),
    )
    result = run_sync(
        postgres_database.sessions, settings_for(postgres_settings), provider=provider
    )
    assert result["status"] == "failed"
    assert "主数据服务暂不可用" in result["error"]
    saved = state(postgres_database)
    assert saved.cursor is None
    assert saved.last_error and "主数据服务暂不可用" in saved.last_error
    assert saved.last_run_at is not None


def test_advisory_lock_prevents_concurrent_run(postgres_settings, postgres_database, users):
    provider = FakeProvider([page([])])
    with postgres_database.engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SYNC_LOCK_KEY})
        result = run_sync(
            postgres_database.sessions, settings_for(postgres_settings), provider=provider
        )
        connection.rollback()
    assert result["status"] == "busy"
    assert provider.change_calls == []


def test_unconfigured_returns_without_network(postgres_settings, postgres_database):
    result = run_sync(
        postgres_database.sessions,
        Settings(
            database_url=postgres_settings.database_url.get_secret_value(),
            app_env="test",
        ),
    )
    assert result["status"] == "unconfigured"


class SinceErrorProvider(FakeProvider):
    def changes(self, after=None, limit=500, *, since=None, actor_user):
        self.change_calls.append((after, since))
        if since is not None:
            raise PnMasterBadRequest("since 无效")
        return self.pages[0]


def test_since_failure_fails_run_and_does_not_advance_state(
    postgres_settings, postgres_database, users
):
    create_product(postgres_database, users, part_id=501, version="2026-10-24T08:00:00+00:00")
    first = FakeProvider(
        [page([change(501, "2026-10-24T08:00:00+00:00")])],
        details={501: detail(501, "2026-10-24T08:00:00+00:00")},
    )
    run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=first)
    saved = state(postgres_database)
    assert saved.cursor == "cursor-1"
    assert saved.cursor_updated_at == datetime(2026, 10, 24, 8, 0, tzinfo=UTC)
    provider = SinceErrorProvider([page([])])
    result = run_sync(
        postgres_database.sessions, settings_for(postgres_settings), provider=provider
    )
    assert result["status"] == "failed"
    assert provider.change_calls == [(None, "2026-10-24T07:50:00+00:00")]
    saved_after = state(postgres_database)
    assert saved_after.cursor == "cursor-1"
    assert saved_after.cursor_updated_at == datetime(2026, 10, 24, 8, 0, tzinfo=UTC)
    assert saved_after.last_error and "since 无效" in saved_after.last_error


class DailySnapshotProvider:
    def __init__(self, part_id=601):
        self.part_id = part_id

    def fetch(self, items):
        key, _ = next(iter(items.items()))
        return {
            key: {
                "status": "exact",
                "part_id": self.part_id,
                "pn": "SYNC",
                "upstream_updated_at": "2026-10-25T00:00:00+00:00",
                "fields": {"brand": "每日品牌"},
            }
        }


def test_daily_snapshot_refresh_preserves_write_through_baseline(
    postgres_settings, postgres_database, users
):
    from app.services.itsp_catalog import sync_catalog

    pn_id, _, _ = create_product(
        postgres_database, users, part_id=601, version=None, brand="旧品牌"
    )
    result = sync_catalog(
        postgres_database.sessions,
        settings_for(postgres_settings, write_through=True),
        provider=DailySnapshotProvider(),
    )
    assert result["status"] == "ok"
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "每日品牌"
        assert pn.itsp_snapshot["pn_master_version"] == "2026-10-25T00:00:00+00:00"


def test_daily_snapshot_switch_off_does_not_add_master_version(
    postgres_settings, postgres_database, users
):
    from app.services.itsp_catalog import sync_catalog

    pn_id, _, _ = create_product(
        postgres_database, users, part_id=602, version=None, brand="旧品牌"
    )
    sync_catalog(
        postgres_database.sessions,
        settings_for(postgres_settings),
        provider=DailySnapshotProvider(part_id=602),
    )
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert "pn_master_version" not in pn.itsp_snapshot


def test_sync_summary_prefers_nonempty_itsp_summary(postgres_settings, postgres_database, users):
    pn_id, _, _ = create_product(postgres_database, users, part_id=701)
    provider = FakeProvider(
        [page([change(701, "2026-10-24T08:00:00+00:00")])],
        details={
            701: detail(701, "2026-10-24T08:00:00+00:00", summary="itsp 简介", description="旧描述")
        },
    )
    run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=provider)
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.summary == "itsp 简介"
        assert pn.itsp_snapshot["pn_master_fields"] == {
            "summary": "itsp 简介",
            "description": "旧描述",
        }


def test_sync_summary_null_falls_back_to_description(postgres_settings, postgres_database, users):
    pn_id, _, _ = create_product(postgres_database, users, part_id=702)
    provider = FakeProvider(
        [page([change(702, "2026-10-24T08:00:00+00:00")])],
        details={
            702: detail(
                702, "2026-10-24T08:00:00+00:00", summary=None, description="来自 description"
            )
        },
    )
    run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=provider)
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.summary == "来自 description"


def test_sync_summary_empty_does_not_clear_existing_display(
    postgres_settings, postgres_database, users
):
    pn_id, _, _ = create_product(postgres_database, users, part_id=703, summary="shop 已有简介")
    provider = FakeProvider(
        [page([change(703, "2026-10-24T08:00:00+00:00")])],
        details={703: detail(703, "2026-10-24T08:00:00+00:00", summary=None, description=None)},
    )
    run_sync(postgres_database.sessions, settings_for(postgres_settings), provider=provider)
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.summary == "shop 已有简介"
        assert pn.itsp_snapshot["fields"].get("summary") is None
