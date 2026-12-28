"""合并预览纯读，且不能删除正在恢复或等待恢复的 AI 图片。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select
from test_ai_image_recovery import seed  # noqa: F401 -- 复用真实预留/证据 fixture
from test_alias_merges import (
    assert_pending_merge_blocked,
    payload,
    picture,
    product,
)

from app.ai_image_recovery_models import AiImageRecovery
from app.alias_schemas import MergeCreate
from app.models import PN, AliasMerge, AuditLog, Image, PnMergeReservation, now_utc
from app.services import ai_image_recovery
from app.services.alias_merges import prepare_merge
from app.services.storage import MemoryStorage


@pytest.mark.parametrize("status", ["pending", "waiting_cloud", "running", "expired_lease"])
def test_unfinished_recovery_blocks_even_if_image_status_changed(
    login_client, postgres_database, status
):
    client = login_client()
    source, target = product(client, "RECOVERING-SOURCE"), product(client, "RECOVERING-TARGET")
    with postgres_database.sessions() as session:
        image_id = picture(session, MemoryStorage(), source["id"], "orange", status="candidate")
    with postgres_database.sessions.begin() as session:
        session.add(
            AiImageRecovery(
                image_id=image_id,
                pn_id=UUID(source["id"]),
                status="running" if status == "expired_lease" else status,
                attempts=1,
                lease_token=uuid4() if status in {"running", "expired_lease"} else None,
                locked_until=now_utc() + timedelta(minutes=-1 if status == "expired_lease" else 5),
            )
        )
    assert_pending_merge_blocked(client, source, target)
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "candidate"
        assert session.get(AiImageRecovery, image_id).attempts == 1
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 0
        assert session.scalar(select(func.count()).select_from(PnMergeReservation)) == 0


def test_valid_preview_has_no_data_mutations_or_audit_write(login_client, postgres_database):
    client = login_client()
    source, target = product(client, "PURE-SOURCE"), product(client, "PURE-TARGET")
    with postgres_database.sessions() as session:
        image_id = picture(session, MemoryStorage(), source["id"], "orange", status="candidate")
    mutations = []

    def track(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            mutations.append(statement.lstrip().split()[0].upper())

    event.listen(postgres_database.engine, "before_cursor_execute", track)
    try:
        first = payload(client, source, target)
        second = payload(client, source, target)
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", track)
    assert first["version_token"] == second["version_token"]
    assert mutations == []
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "candidate"
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 0


def test_actual_recovery_cloud_gap_cannot_be_reclaimed_by_preview_or_confirmation(
    seed, login_client  # noqa: F811 -- pytest 通过导入的 fixture 注入
):
    client = login_client()
    source = client.get(f"/api/pn/{seed.pn_id}").json()
    target = product(client, "RECOVERY-MERGE-TARGET")
    inspected = []

    class ConcurrentPreview:
        def inspect(self, *args, **kwargs):
            # recover_one 已提交 running 租约并释放锁；API 请求使用另一会话。
            with seed.sessions() as session:
                active = session.get(AiImageRecovery, seed.image_id)
                assert active.status == "running" and active.locked_until > now_utc()
            assert_pending_merge_blocked(client, source, target)
            with seed.sessions() as session:
                assert session.get(Image, seed.image_id).status == "processing"
                assert session.get(AiImageRecovery, seed.image_id).status == "running"
            inspected.append(True)
            return seed.cloud.inspect(*args, **kwargs)

        def copy(self, *args, **kwargs):
            return seed.cloud.copy(*args, **kwargs)

    assert ai_image_recovery.recover_one(seed.sessions, ConcurrentPreview(), seed.storage)
    assert inspected
    with seed.sessions() as session:
        assert session.get(Image, seed.image_id).status == "candidate"
        assert session.get(AiImageRecovery, seed.image_id).status == "recovered"
        assert session.scalar(select(func.count()).select_from(AliasMerge)) == 0
        assert not session.scalar(
            select(AuditLog).where(AuditLog.action == "image.reclaim_unpublished_crawl")
        )
    assert seed.storage.objects[seed.target] == seed.storage.objects[seed.source]
    assert client.post(
        "/api/alias-merges/preview",
        json={"source_pn_id": str(seed.pn_id), "target_pn_id": target["id"]},
    ).status_code == 200


def test_confirmation_rechecks_recovery_after_waiting_for_pn_lock(
    login_client, postgres_database
):
    client = login_client()
    source, target = product(client, "LOCK-SOURCE"), product(client, "LOCK-TARGET")
    with postgres_database.sessions() as session:
        image_id = picture(session, MemoryStorage(), source["id"], "orange", status="candidate")
    request = MergeCreate(**payload(client, source, target))
    started = Event()

    def track(connection, cursor, statement, parameters, context, executemany):
        if "FROM pn " in statement and "FOR UPDATE" in statement:
            started.set()

    def confirm():
        with postgres_database.sessions() as session:
            try:
                prepare_merge(session, request, UUID(source["created_by"]))
            except HTTPException as error:
                return error.status_code, error.detail
            return 202, "unexpectedly prepared"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with postgres_database.sessions.begin() as owner:
            owner.scalar(select(PN).where(PN.id == UUID(source["id"])).with_for_update())
            owner.add(
                AiImageRecovery(
                    image_id=image_id, pn_id=UUID(source["id"]), status="running",
                    lease_token=uuid4(), locked_until=now_utc() + timedelta(minutes=5),
                )
            )
            event.listen(postgres_database.engine, "before_cursor_execute", track)
            future = pool.submit(confirm)
            try:
                assert started.wait(5), "确认请求应先等待已有 PN 锁"
            finally:
                event.remove(postgres_database.engine, "before_cursor_execute", track)
        status, message = future.result(timeout=5)
    assert status == 409 and "图片处理或恢复未完成" in message
    with postgres_database.sessions() as session:
        assert session.get(AiImageRecovery, image_id).status == "running"
        assert session.get(Image, image_id).status == "candidate"
        assert session.scalar(select(func.count()).select_from(PnMergeReservation)) == 0
