"""D-0087. Merge pure reads, retain per-request checks and side effects."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.models.dimensions import DimPart
from app.models.maintenance_project import MaintenanceProject
from app.models.system import SysAccessLog, SysAuditLog
from app.services import maintenance_boss_board as board, part_resolver
from app.services.maintenance_board_worker import rebuild_once
from tests.boss_board_helpers import boss_client, make_project

PROJECTS = "/api/maintenance/boss-board/projects"
SEARCH = "/api/parts/search"


@pytest.fixture
def accelerated(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "maintenance_read_acceleration", True)
    monkeypatch.setattr(settings, "maintenance_board_precompute", True)


def audit_count(db, action):
    return db.scalar(select(func.count()).select_from(SysAccessLog).where(
        SysAccessLog.action == action,
    ))


def test_one_origin_distinct_audits_and_parameter_keys(db, accelerated, monkeypatch):
    make_project(db, "project-A")
    make_project(db, "project-B")
    origins = []
    projects = board.projects

    def counted(*args, **kwargs):
        origins.append(kwargs.copy())
        return projects(*args, **kwargs)

    monkeypatch.setattr(board, "projects", counted)
    client = boss_client(db)
    # Startup also polls for work. Exercise coalescing under one stable generation.
    assert rebuild_once() == 2
    with client:
        with ThreadPoolExecutor(4) as pool:
            replies = list(pool.map(lambda _: client.get(PROJECTS), range(4)))
        assert all(r.status_code == 200 and r.headers["cache-control"] == "no-store" for r in replies)
        assert all(r.json() == replies[0].json() for r in replies)
        assert len(origins) == 1
        assert audit_count(db, "boss_board_projects") == 4
        assert replies[0].json()["access_revision"]
        assert client.get(PROJECTS, params={"page": 2}).json()["rows"] == []
        for q in ("project-A", "project-A", "project-B"):
            response = client.post(PROJECTS + "/search", json={"q": q})
            assert response.json()["rows"][0]["display_name"] == q
        assert len(origins) == 4
        assert audit_count(db, "boss_board_projects_search") == 3


@pytest.mark.parametrize("enabled", [True, False])
def test_page_revisions_distinguish_content_from_access(db, accelerated, monkeypatch, enabled):
    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", enabled)
    pid = make_project(db, "STABLE").project_id
    client = boss_client(db)
    rebuild_once()
    first = client.get(PROJECTS).json()
    assert first["access_revision"] and first["business_revision"]
    with SessionLocal.begin() as writer:
        writer.execute(update(MaintenanceProject).where(
            MaintenanceProject.project_id == pid,
        ).values(display_name="changed"))
    changed = client.post(PROJECTS + "/search", json={"q": "changed"}).json()
    assert changed["access_revision"] == first["access_revision"]
    assert changed["business_revision"] != first["business_revision"]
    assert changed["rows"][0]["project_id"] == pid


def test_sort_rejection_is_audited_even_when_data_changes(db, accelerated, monkeypatch):
    pid = make_project(db).project_id
    client = boss_client(db, with_cost=False, with_profit=True)
    original = board.projects

    def move_during_rejection(*args, **kwargs):
        with SessionLocal.begin() as writer:
            writer.execute(update(MaintenanceProject).where(
                MaintenanceProject.project_id == pid,
            ).values(display_name="concurrent"))
        return original(*args, **kwargs)

    monkeypatch.setattr(board, "projects", move_during_rejection)
    result = client.get(PROJECTS, params={"sort": "cost_ratio"})
    assert result.status_code == 422
    assert audit_count(db, "boss_board_projects") == 1


def test_commit_during_read_discards_old_values_and_audits_once(db, accelerated, monkeypatch):
    pid = make_project(db).project_id
    projects = board.projects
    calls = []

    def rename_after_read(*args, **kwargs):
        result = projects(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            with SessionLocal.begin() as other:
                other.execute(update(MaintenanceProject).where(
                    MaintenanceProject.project_id == pid,
                ).values(display_name="new name"))
        return result

    monkeypatch.setattr(board, "projects", rename_after_read)
    client = boss_client(db)
    result = client.get(f"{PROJECTS}/{pid}")
    assert result.status_code == 200 and result.json()["display_name"] == "new name"
    assert len(calls) == 2
    assert audit_count(db, "boss_board_project") == 1


def test_merged_search_logs_misses_per_request_and_invalidates_on_insert(db, accelerated, monkeypatch):
    original = part_resolver.resolve
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(part_resolver, "resolve", counted)
    pn = "DEMO9876Q"
    client = boss_client(db)
    rebuild_once()
    with client:
        for _ in range(2):
            assert client.get(SEARCH, params={"q": pn}).json()["total"] == 0
        assert len(calls) == 1
        assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
            SysAuditLog.action == "search_miss",
        )) == 2
        db.add(DimPart(pn_std=pn, description="synthetic"))
        db.commit()
        for deferred in (True, False):
            result = client.get(SEARCH, params={"q": pn, "defer_similar": deferred})
            assert result.json()["exact"] and bool(result.json().get("similar_deferred")) == deferred
        assert len(calls) == 3
        assert audit_count(db, "search") == 4


def test_audit_failure_cannot_return_a_successful_cached_read(db, accelerated, monkeypatch):
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.services import maintenance_read_api

    failures = []
    monkeypatch.setattr(
        maintenance_read_api, "report_audit_failure",
        lambda kind, exc: failures.append((kind, type(exc))),
    )

    def fail_if_audit(session, *_):
        if any(isinstance(row, SysAccessLog) for row in session.new):
            raise RuntimeError("test-only audit failure")

    client = boss_client(db)
    rebuild_once()
    with client:
        assert client.get(PROJECTS).status_code == 200
        event.listen(Session, "before_flush", fail_if_audit)
        try:
            assert client.get(PROJECTS).status_code == 503
            assert client.get(SEARCH, params={"browse": True, "q": "test"}).status_code == 503
        finally:
            event.remove(Session, "before_flush", fail_if_audit)
        assert audit_count(db, "boss_board_projects") == 1
        assert audit_count(db, "search") == 0
        assert failures == [("access", RuntimeError), ("access", RuntimeError)]


@pytest.mark.parametrize("enabled", [True, False])
def test_browse_releases_read_connection_before_identity_and_audit(db, accelerated, monkeypatch, enabled):
    from app.services import maintenance_read_api, part_overview

    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", enabled)
    client = boss_client(db)
    readers = []
    original_query = part_overview.search_parts
    original_finish = maintenance_read_api._finish

    def browse(reader, *args, **kwargs):
        result = original_query(reader, *args, **kwargs)
        assert reader.in_transaction()
        readers.append(reader)
        return result

    def checked_finish(*args, **kwargs):
        # 不能占着查询连接排队再借一条做身份复核，否则高峰时会耗尽连接池。
        assert readers and not readers[-1].in_transaction()
        return original_finish(*args, **kwargs)

    monkeypatch.setattr(part_overview, "search_parts", browse)
    monkeypatch.setattr(maintenance_read_api, "_finish", checked_finish)
    for _ in range(2):
        res = client.get(SEARCH, params={"browse": True, "q": "NOT_IN_CATALOG"})
        assert res.status_code == 200 and res.json()["total"] == 0
    assert len(readers) == 2
    assert audit_count(db, "search") == 2


@pytest.mark.parametrize("enabled", [True, False])
def test_symbol_only_queries_are_accesses_but_not_catalog_misses(db, accelerated, monkeypatch, enabled):
    monkeypatch.setattr(get_settings(), "maintenance_read_acceleration", enabled)
    client = boss_client(db)
    rebuild_once()
    with client:
        for _ in range(2):
            response = client.get(SEARCH, params={"q": "!!!"})
            assert response.status_code == 200 and response.json()["total"] == 0
        assert audit_count(db, "search") == 2
        assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
            SysAuditLog.action == "search_miss",
        )) == 0


@pytest.mark.parametrize("defer", [False, True])
def test_receipts_during_part_search_do_not_starve_resolver(db, accelerated, monkeypatch, defer):
    from sqlalchemy import text

    project_id = make_project(db).project_id
    pn = "RESOLVE90123"
    db.add(DimPart(pn_std=pn, description="synthetic"))
    db.commit()
    client = boss_client(db)
    rebuild_once()
    original = part_resolver.resolve
    calls = []

    def while_receiving(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(1)
        with SessionLocal.begin() as writer:
            writer.execute(text("""
                INSERT INTO maintenance_rkd_return_line
                    (rkd_line_id, project_id, source, head_no, source_ref, pn, qty)
                VALUES (:ref, :pid, 'manual', 'h', :ref, 'PN', 1)
            """), {"ref": f"concurrent-{len(calls)}", "pid": project_id})
        rebuild_once()
        return result

    monkeypatch.setattr(part_resolver, "resolve", while_receiving)
    result = client.get(SEARCH, params={"q": pn, "defer_similar": defer})
    assert result.status_code == 200, result.text
    assert result.json()["items"][0]["pn_std"] == pn
    assert len(calls) == 1
    assert audit_count(db, "search") == 1


def test_part_update_published_during_query_still_discards_old_hit(db, accelerated, monkeypatch):
    pn = "RESOLVE90124"
    db.add(DimPart(pn_std=pn, description="before"))
    db.commit()
    client = boss_client(db)
    rebuild_once()
    original = part_resolver.resolve
    calls = []

    def change_catalog(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            with SessionLocal.begin() as writer:
                writer.execute(update(DimPart).where(DimPart.pn_std == pn).values(description="after"))
            rebuild_once()
        return result

    monkeypatch.setattr(part_resolver, "resolve", change_catalog)
    result = client.get(SEARCH, params={"q": pn})
    assert result.status_code == 200
    assert result.json()["items"][0]["description"] == "after"
    assert len(calls) == 2
    assert audit_count(db, "search") == 1


def test_queue_wait_uses_read_snapshot_and_never_caches_under_old_key(db, accelerated, monkeypatch):
    from app.services import maintenance_read_api as api, maintenance_read_queue as queue

    pid = make_project(db, "before").project_id
    client = boss_client(db)
    rebuild_once()
    attempts = []
    pending = True

    async def delayed(key, load, **kwargs):
        async def after_wait():
            with SessionLocal.begin() as writer:
                writer.execute(update(MaintenanceProject).where(
                    MaintenanceProject.project_id == pid,
                ).values(display_name=f"after-{len(attempts)}"))
            attempts.append(key)
            return await load()

        result = await queue.cached_read(key, after_wait if pending else load, **kwargs)
        if pending:
            assert queue.maintenance_read_stats()["cache_entries"] == 0
        return result

    monkeypatch.setattr(api, "cached_read", delayed)
    with client:
        result = client.post(PROJECTS + "/search", json={"q": "after"})
        assert result.status_code == 200 and len(attempts) == 1
        assert result.json()["rows"][0]["display_name"] == "after-0"
        pending = False
        again = client.post(PROJECTS + "/search", json={"q": "after"})
        assert again.json()["access_revision"] == result.json()["access_revision"]
        assert audit_count(db, "boss_board_projects_search") == 2


def test_three_changes_during_actual_reads_still_reject_the_response(db, accelerated, monkeypatch):
    pid = make_project(db).project_id
    client = boss_client(db)
    rebuild_once()
    calls = []
    original = board.projects

    def keep_changing(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(1)
        with SessionLocal.begin() as writer:
            writer.execute(update(MaintenanceProject).where(
                MaintenanceProject.project_id == pid,
            ).values(display_name=f"changed-{len(calls)}"))
        return result

    monkeypatch.setattr(board, "projects", keep_changing)
    result = client.get(PROJECTS)
    assert result.status_code == 503 and len(calls) == 3
    assert audit_count(db, "boss_board_projects") == 1


@pytest.mark.parametrize("orders", [True, False])
def test_other_projects_receipts_do_not_starve_project_reads(db, accelerated, monkeypatch, orders):
    from sqlalchemy import text

    pid, other = [make_project(db, name).project_id for name in ("target", "unrelated")]
    client = boss_client(db)
    rebuild_once()
    name = "project_orders" if orders else "projects"
    original = getattr(board, name)
    calls = []

    def receive_elsewhere(*args, **kwargs):
        data = original(*args, **kwargs)
        calls.append(1)
        with SessionLocal.begin() as writer:
            writer.execute(text("""
                INSERT INTO maintenance_rkd_return_line
                    (rkd_line_id, project_id, source, head_no, source_ref, pn, qty)
                VALUES (:ref, :pid, 'manual', 'h', :ref, 'PN', 1)
            """), {"ref": f"elsewhere-{len(calls)}", "pid": other})
        rebuild_once()
        return data

    monkeypatch.setattr(board, name, receive_elsewhere)
    result = client.get(f"{PROJECTS}/{pid}" + ("/orders" if orders else ""))
    assert result.status_code == 200, result.text
    assert len(calls) == 1
    assert audit_count(db, "boss_board_project_orders" if orders else "boss_board_project") == 1
