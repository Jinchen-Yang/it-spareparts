"""三个镜像入口以真实事务/锁等待交错，含尚无导入映射的首次绑定。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event, local
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text

from app.catalog_import_models import CatalogPartLink
from app.config import Settings
from app.models import PN, AgentJob, StockTxn, now_utc
from app.services.catalog import refresh_catalog
from app.services.catalog_delivery import receive_delivery
from app.services.catalog_import import run_import
from app.services.itsp_catalog import CatalogUnavailable, sync_catalog
from app.services.pn_master_sync import apply_detail

pytestmark = pytest.mark.postgres
OLD = "2026-10-29T00:00:00Z"
NEW = "2026-10-29T00:01:00Z"
SETTINGS = Settings(app_env="test")


def catalog_item(version=NEW, **extra):
    return {
        "partId": 17,
        "pnStd": "MIRROR-17",
        "status": "active",
        "mergedIntoId": None,
        "updatedAt": version,
        "brand": "新品牌" if version == NEW else "旧品牌",
        "specs": [],
        **extra,
    }


class Notification:
    def __init__(self, item):
        self.item = item

    def parts_by_ids(self, ids):
        return [self.item]


def notify(database, item=None):
    return receive_delivery(
        database.sessions,
        SETTINGS,
        uuid4(),
        17,
        provider=Notification(item or catalog_item()),
    )


def product(database, users, *, linked):
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm="MIRROR-17",
            pn_display="MIRROR-17",
            created_by=users["admin"].id,
            itsp_snapshot={
                "status": "exact",
                "part_id": 17,
                "upstream_updated_at": OLD,
                "fields": {"brand": "旧品牌"},
            },
        )
        session.add(pn)
        session.flush()
        refresh_catalog(session, pn)
        if linked:
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=17,
                    pn_id=pn.id,
                    pn_std="MIRROR-17",
                    status="active",
                    upstream_updated_at=datetime.fromisoformat(OLD),
                    last_seen_at=now_utc(),
                )
            )
        return pn.id


def interleave(database, old_writer, new_writer):
    """旧读完成 -> 新写持锁未提交 -> 旧写真实阻塞 -> 新提交 -> 旧写复核。"""
    fetched, resume_fetch, new_written, commit_new, lock_started = (Event() for _ in range(5))
    role = local()
    blocked_pid = []

    def pause_old_read():
        fetched.set()
        assert resume_fetch.wait(10), "未释放旧读取屏障"

    def hold_new_commit(session):
        if getattr(role, "value", None) == "new":
            new_written.set()
            assert commit_new.wait(10), "未释放新事务提交屏障"

    def capture_lock(connection, cursor, statement, parameters, context, executemany):
        if (
            getattr(role, "value", None) == "old"
            and resume_fetch.is_set()
            and ("pg_advisory_xact_lock" in statement or "FOR UPDATE" in statement)
        ):
            blocked_pid[:] = [connection.connection.driver_connection.info.backend_pid]
            lock_started.set()

    def run(role_name, writer, *args):
        role.value = role_name
        return writer(*args)

    event.listen(database.sessions, "before_commit", hold_new_commit)
    event.listen(database.engine, "before_cursor_execute", capture_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            old = pool.submit(run, "old", old_writer, pause_old_read)
            new = None
            try:
                assert fetched.wait(10), "旧读取未到达屏障"
                new = pool.submit(run, "new", new_writer)
                assert new_written.wait(10), "新写入未到达提交屏障"
                resume_fetch.set()
                assert lock_started.wait(10), "旧写入未尝试数据库锁"
                deadline = monotonic() + 5
                with database.engine.connect() as connection:
                    while True:
                        waiting = connection.scalar(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                                "WHERE pid = :pid AND NOT granted)"
                            ),
                            {"pid": blocked_pid[0]},
                        )
                        if waiting:
                            break
                        assert not old.done(), "旧入口未等待新镜像事务（首次绑定无 link）"
                        assert monotonic() < deadline, "未观测到真实 PostgreSQL 锁等待"
                        sleep(0.01)
                commit_new.set()
                new_result = new.result(timeout=10)
                old_result = old.result(timeout=10)
            finally:
                resume_fetch.set()
                commit_new.set()
                # Future 的异常由主断言/结果读取传播，不能遗留后台测试线程。
                if new is not None:
                    new.result(timeout=10)
                if not old.done():
                    old.result(timeout=10)
    finally:
        event.remove(database.sessions, "before_commit", hold_new_commit)
        event.remove(database.engine, "before_cursor_execute", capture_lock)
    return old_result, new_result


def assert_new_mirror(database, pn_id, *, linked=True):
    with database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.brand == "新品牌"
        assert pn.itsp_snapshot["status"] == "exact"
        assert pn.itsp_snapshot["part_id"] == 17
        assert pn.itsp_snapshot["upstream_updated_at"] == NEW
        assert "error" not in pn.itsp_snapshot
        if linked:
            link = session.get(CatalogPartLink, ("itsp", 17))
            assert link.pn_id == pn_id and link.status == "active"
            assert link.upstream_updated_at == datetime.fromisoformat(NEW)
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 0
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 0


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("reply", ["exact", "not_found", "unavailable"])
def test_daily_waits_for_notification_then_rechecks_source(postgres_database, users, linked, reply):
    pn_id = product(postgres_database, users, linked=linked)

    def old_writer(pause):
        class Delayed:
            def fetch(self, items):
                pause()
                if reply == "unavailable":
                    raise CatalogUnavailable("合成旧请求失败")
                snapshot = {"status": reply, "fields": {"brand": "旧响应"}}
                if reply == "exact":
                    snapshot.update(part_id=17, upstream_updated_at=OLD)
                return {str(pn_id): snapshot}

        return sync_catalog(
            postgres_database.sessions, SETTINGS, pn_ids=[pn_id], force=True, provider=Delayed()
        )

    interleave(postgres_database, old_writer, lambda: notify(postgres_database))
    assert_new_mirror(postgres_database, pn_id)


@pytest.mark.parametrize("linked", [False, True])
def test_changes_waits_for_notification_including_first_binding(postgres_database, users, linked):
    pn_id = product(postgres_database, users, linked=linked)

    def old_writer(pause):
        # 缓存的 ORM 对象也必须锁后刷新，模拟 master API 先读后请求上游。
        with postgres_database.sessions.begin() as session:
            cached_pn = session.get(PN, pn_id)
            cached_link = session.get(CatalogPartLink, ("itsp", 17))
            pause()
            result = apply_detail(
                session,
                17,
                {
                    "part_id": 17,
                    "pn_std": "MIRROR-17",
                    "status": "active",
                    "version": OLD,
                    "fields": {"brand": "旧 changes"},
                    "specs": {},
                },
                now_utc(),
            )
            assert cached_pn is not None
            if linked:
                assert cached_link is not None
            return result

    result, _ = interleave(postgres_database, old_writer, lambda: notify(postgres_database))
    assert result == "unchanged"
    assert_new_mirror(postgres_database, pn_id)


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("old_status", ["active", "merged"])
def test_old_list_waits_for_notification_before_first_link_read(
    postgres_database, users, monkeypatch, fallback, old_status
):
    pn_id = product(postgres_database, users, linked=False)
    if fallback:
        monkeypatch.setattr("app.services.catalog_import._plan_bulk_page", lambda *args: None)

    def old_writer(pause):
        class Page:
            def list_parts(self, cursor, limit):
                pause()
                old = catalog_item(
                    OLD, status=old_status, mergedIntoId=99 if old_status == "merged" else None
                )
                return {
                    "schemaVersion": 1,
                    "items": [old],
                    "nextCursor": "old-page",
                    "hasMore": False,
                }

        return run_import(postgres_database.sessions, SETTINGS, provider=Page())

    result, _ = interleave(postgres_database, old_writer, lambda: notify(postgres_database))
    assert result["status"] == "completed" and result["unchanged_count"] == 1
    assert_new_mirror(postgres_database, pn_id)


@pytest.mark.parametrize("writer", ["notification", "list"])
def test_first_binding_rechecks_daily_source_version_after_shared_lock(
    postgres_database, users, writer
):
    pn_id = product(postgres_database, users, linked=False)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        pn.itsp_snapshot = {}
        refresh_catalog(session, pn)

    def old_writer(pause):
        if writer == "notification":

            class Delayed(Notification):
                def parts_by_ids(self, ids):
                    pause()
                    return super().parts_by_ids(ids)

            return receive_delivery(
                postgres_database.sessions,
                SETTINGS,
                uuid4(),
                17,
                provider=Delayed(catalog_item(OLD)),
            )

        class Page:
            def list_parts(self, cursor, limit):
                pause()
                return {
                    "schemaVersion": 1,
                    "items": [catalog_item(OLD)],
                    "nextCursor": "old",
                    "hasMore": False,
                }

        return run_import(postgres_database.sessions, SETTINGS, provider=Page())

    class Daily:
        def fetch(self, items):
            return {
                str(pn_id): {
                    "status": "exact",
                    "part_id": 17,
                    "upstream_updated_at": NEW,
                    "fields": {"brand": "新品牌"},
                }
            }

    result, _ = interleave(
        postgres_database,
        old_writer,
        lambda: sync_catalog(
            postgres_database.sessions, SETTINGS, pn_ids=[pn_id], force=True, provider=Daily()
        ),
    )
    assert result == "unchanged" if writer == "notification" else result["unchanged_count"] == 1
    assert_new_mirror(postgres_database, pn_id, linked=False)


@pytest.mark.parametrize("writer", ["daily", "changes"])
def test_source_identity_is_not_compared_across_parts(postgres_database, users, writer):
    pn_id = product(postgres_database, users, linked=True)
    notify(postgres_database)
    if writer == "changes":
        with postgres_database.sessions.begin() as session:
            assert (
                apply_detail(
                    session,
                    17,
                    {
                        "part_id": 99,
                        "status": "active",
                        "version": "2026-10-29T00:02:00Z",
                        "pn_std": "WRONG-99",
                        "fields": {"brand": "错误身份"},
                        "specs": {},
                    },
                    now_utc(),
                )
                == "missing"
            )
    else:

        class WrongIdentity:
            def fetch(self, items):
                return {
                    str(pn_id): {
                        "status": "exact",
                        "part_id": 99,
                        "upstream_updated_at": "2026-10-29T00:02:00Z",
                        "fields": {"brand": "错误身份"},
                    }
                }

        sync_catalog(postgres_database.sessions, SETTINGS, force=True, provider=WrongIdentity())
    assert_new_mirror(postgres_database, pn_id)


@pytest.mark.parametrize("reply", ["not_found", "unavailable"])
def test_unversioned_daily_rechecks_link_when_tombstone_keeps_pn_snapshot(
    postgres_database, users, reply
):
    pn_id = product(postgres_database, users, linked=True)
    with postgres_database.sessions() as session:
        before = session.get(PN, pn_id).itsp_snapshot

    def old_writer(pause):
        class Delayed:
            def fetch(self, items):
                pause()
                if reply == "unavailable":
                    raise CatalogUnavailable("合成旧请求失败")
                return {str(pn_id): {"status": "not_found", "fields": {}}}

        return sync_catalog(postgres_database.sessions, SETTINGS, force=True, provider=Delayed())

    _, result = interleave(
        postgres_database,
        old_writer,
        lambda: notify(postgres_database, catalog_item(NEW, status="merged", mergedIntoId=99)),
    )
    assert result == "conflict"
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert pn.catalog_active and pn.itsp_snapshot == before
        link = session.get(CatalogPartLink, ("itsp", 17))
        assert link.status == "merged" and link.upstream_updated_at == datetime.fromisoformat(NEW)
