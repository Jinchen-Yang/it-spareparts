"""真实PG+完整解码fake云：共享授权、持久接收、归档幂等、故障与库存边界。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.inbox_models import ImageInbox, InboxJob
from app.inbox_worker import recover_one
from app.main import create_app
from app.models import PN, SKU, Image, UploadSession, now_utc
from app.services.cloud_images import FakeCloudImages
from app.services.cloud_service import CloudGate
from app.services.storage import MemoryStorage, StorageUnavailable
from app.services.vision import VisionCandidate, VisionResult


class Vision:
    async def recognize_pn(self, *args, **kwargs):
        return VisionResult([VisionCandidate("LABEL-123", 0.9)])


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def cloud(storage):
    return FakeCloudImages(storage)


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage, cloud):
    return create_app(
        postgres_settings,
        database=postgres_database,
        storage=storage,
        cloud_images=cloud,
        vision=Vision(),
    )


def ticket(client, database, storage, *, put=True, pn_id=None):
    stream = BytesIO()
    PillowImage.new("RGB", (32, 24), "red").save(stream, "PNG")
    data = stream.getvalue()
    response = client.post(
        "/api/uploads/sign",
        json=dict(filename="label.png", content_type="image/png", bytes=len(data), pn_id=pn_id),
    )
    assert response.status_code == 200, response.text
    identifier = response.json()["upload_id"]
    with database.sessions() as session:
        key = session.get(UploadSession, UUID(identifier)).staging_key
    if put:
        storage.put_if_absent(key, data, "image/png")
    return identifier, key, data


def receive(client, database, storage, **payload):
    upload, source, data = ticket(client, database, storage, pn_id=payload.get("target_pn_id"))
    response = client.post("/api/inbox", json=dict(upload_id=upload, **payload))
    assert response.status_code == 202, response.text
    return response.json(), source, data


def work(database, cloud, storage):
    return recover_one(database.sessions, cloud, storage, vision=Vision())


def item(client, identity):
    return client.get("/api/inbox/" + str(identity)).json()


def product(client, name="EXISTING", **fields):
    response = client.post("/api/pn", json={"pn_display": name, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_receive_is_owner_bound_and_ready_only_after_durable_verified_copy(
    login_client, postgres_database, storage, cloud
):
    client, other = login_client(), login_client("staff")
    upload, source, data = ticket(client, postgres_database, storage)
    assert other.post("/api/inbox", json={"upload_id": upload}).status_code == 403
    row = client.post("/api/inbox", json={"upload_id": upload}).json()
    assert row["status"] == "receiving" and row["url"] is None
    assert client.post("/api/inbox", json={"upload_id": upload}).json()["id"] == row["id"]
    assert (
        client.post("/api/inbox", json={"upload_id": upload, "recognize": True}).status_code == 409
    )
    assert len(other.get("/api/inbox").json()["items"]) == 1
    assert other.get("/api/inbox?mine=true").json()["total"] == 0
    assert work(postgres_database, cloud, storage)
    row = item(other, row["id"])
    assert row["status"] == "ready" and row["url"] and row["width"] == 32
    with postgres_database.sessions() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        assert record.durable_key.startswith("img/inbox/")
        assert storage.objects[record.durable_key] == data
        assert session.scalar(select(func.count()).select_from(Image)) == 0
        assert session.scalar(select(func.count()).select_from(PN)) == 0
    assert work(postgres_database, cloud, storage)
    assert item(client, row["id"])["thumb_url"]


def test_cross_user_confirmation_archives_once_without_inventory(
    login_client, postgres_database, storage, cloud
):
    uploader, staff = login_client(), login_client("staff")
    pn = product(uploader)
    row, _, _ = receive(uploader, postgres_database, storage)
    assert work(postgres_database, cloud, storage)
    row = item(staff, row["id"])
    payload = dict(expected_revision=row["revision"], idempotency_key=str(uuid4()), pn_id=pn)
    response = staff.post(f"/api/inbox/{row['id']}/confirm", json=payload)
    assert response.status_code == 202, response.text
    assert staff.post(f"/api/inbox/{row['id']}/confirm", json=payload).status_code == 202
    assert work(postgres_database, cloud, storage)
    result = item(staff, row["id"])
    assert result["status"] == "assigned" and result["image_id"]
    assert result["classified_by"]["id"] != result["uploaded_by"]["id"]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0
    assert (
        staff.post(f"/api/inbox/{row['id']}/confirm", json=payload).json()["image_id"]
        == result["image_id"]
    )
    assert (
        uploader.post(
            "/api/images", json={"upload_id": row["upload_id"], "pn_id": pn, "source": "phone"}
        ).status_code
        == 409
    )
    assert staff.post("/api/recognize", json={"upload_id": row["upload_id"]}).status_code == 403
    assert uploader.post("/api/recognize", json={"upload_id": row["upload_id"]}).status_code == 409


def test_known_target_continues_without_browser_and_new_pn_requires_explicit_choice(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    pn = product(client)
    row, _, _ = receive(client, postgres_database, storage, target_pn_id=pn)
    assert work(postgres_database, cloud, storage)
    assert item(client, row["id"])["status"] == "assigning"
    assert work(postgres_database, cloud, storage)
    assert item(client, row["id"])["status"] == "assigned"
    unknown, _, _ = receive(client, postgres_database, storage)
    assert work(postgres_database, cloud, storage)
    current = item(client, unknown["id"])
    payload = dict(
        expected_revision=current["revision"], idempotency_key=str(uuid4()), new_pn="EXISTING"
    )
    response = client.post(f"/api/inbox/{current['id']}/confirm", json=payload)
    assert response.status_code == 409 and response.json()["detail"]["pn_id"] == pn
    payload["new_pn"] = "NEW-123"
    assert client.post(f"/api/inbox/{current['id']}/confirm", json=payload).status_code == 202
    assert work(postgres_database, cloud, storage)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(PN)) == 2
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0


def test_copy_response_lost_reuses_durable_target_after_staging_disappears(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    client = login_client()
    row, source, _ = receive(client, postgres_database, storage)
    original = cloud.copy

    def lost(*args, **kwargs):
        original(*args, **kwargs)
        raise StorageUnavailable("simulated lost response")

    monkeypatch.setattr(cloud, "copy", lost)
    assert work(postgres_database, cloud, storage)
    storage.delete_staging(source)
    monkeypatch.setattr(cloud, "copy", original)
    with postgres_database.sessions.begin() as session:
        session.scalar(select(InboxJob).where(InboxJob.kind == "receive")).available_at = now_utc()
    assert work(postgres_database, cloud, storage)
    assert item(client, row["id"])["status"] == "ready"


def test_cloud_pause_preserves_attempt_and_recovers_same_inbox(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage)
    original = cloud.inspect

    def paused(*a, **kw):
        raise CloudGate(postgres_database.sessions).pause("debt")

    monkeypatch.setattr(cloud, "inspect", paused)
    assert work(postgres_database, cloud, storage)
    with postgres_database.sessions() as session:
        job = session.scalar(select(InboxJob).where(InboxJob.kind == "receive"))
        assert (job.status, job.attempts) == ("waiting_cloud", 0)
        job_id = job.id
    assert not work(postgres_database, cloud, storage)
    gate = CloudGate(postgres_database.sessions)
    future = now_utc() + timedelta(minutes=6)
    token = gate.claim_probe(now=future)
    assert gate.finish_probe(token, healthy=True, now=future)
    monkeypatch.setattr(cloud, "inspect", original)
    assert work(postgres_database, cloud, storage)
    with postgres_database.sessions() as session:
        assert session.get(InboxJob, job_id).status == "done"
    assert item(client, row["id"])["status"] == "ready"


def test_soft_claim_takeover_and_revision_conflicts(
    login_client, postgres_database, storage, cloud
):
    admin, staff = login_client(), login_client("staff")
    row, _, _ = receive(admin, postgres_database, storage)
    assert work(postgres_database, cloud, storage)
    row = item(admin, row["id"])
    path = f"/api/inbox/{row['id']}/claim"
    owned = admin.post(path, json={"expected_revision": row["revision"]}).json()
    assert staff.post(path, json={"expected_revision": owned["revision"]}).status_code == 409
    transferred = staff.post(path, json={"expected_revision": owned["revision"], "take_over": True})
    assert transferred.status_code == 200
    assert (
        admin.delete(path, params={"expected_revision": transferred.json()["revision"]}).status_code
        == 403
    )
    assert staff.delete(path, params={"expected_revision": owned["revision"]}).status_code == 409


def test_recognition_runs_in_background_and_soft_delete_retains_original(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    row, _, data = receive(client, postgres_database, storage, recognize=True)
    for _ in range(3):
        assert work(postgres_database, cloud, storage)
    current = item(client, row["id"])
    assert current["recognition_status"] == "done"
    assert current["candidates"][0]["raw_pn"] == "LABEL-123"
    response = client.delete(
        f"/api/inbox/{row['id']}", params={"expected_revision": current["revision"]}
    )
    assert response.status_code == 200 and response.json()["status"] == "deleted"
    assert response.json()["url"] is None
    with postgres_database.sessions() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        assert storage.objects[record.durable_key] == data


def test_recognition_timing_log_has_phase_ms_and_counts_only(
    login_client, postgres_database, storage, cloud, caplog
):
    """分阶段耗时日志只含毫秒与计数：不泄露 URL、存储键或暂存路径片段。"""
    import logging

    client = login_client()
    row, _, _ = receive(client, postgres_database, storage, recognize=True)
    with caplog.at_level(logging.INFO, logger="app.inbox_worker"):
        for _ in range(3):
            assert work(postgres_database, cloud, storage)
    timings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "app.inbox_worker" and "inbox.recognize.timing" in record.getMessage()
    ]
    assert len(timings) == 1
    message = timings[0]
    for field in (
        "cloud_ms=",
        "model_ms=",
        "match_ms=",
        "persist_ms=",
        "candidates=",
        "category_count=",
    ):
        assert field in message
    for forbidden in ("http", "fake-storage", "img/", "staging", "categories="):
        assert forbidden not in message


def test_recognition_match_ms_excludes_audit_and_commit(
    login_client, postgres_database, storage, cloud, monkeypatch, caplog
):
    """假时钟分段推进，精确钉住匹配与持久化边界，不依赖 sleep 或机器耗时。"""
    import logging

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app import inbox_worker
    from app.services import inbox, recognition_matches

    client = login_client()
    receive(client, postgres_database, storage, recognize=True)
    for _ in range(2):
        assert work(postgres_database, cloud, storage)

    elapsed_ms = 0
    phases = []

    def advance(phase, milliseconds):
        nonlocal elapsed_ms
        elapsed_ms += milliseconds
        phases.append(phase)

    def timed(original, phase, milliseconds):
        def wrapped(*args, **kwargs):
            result = original(*args, **kwargs)
            advance(phase, milliseconds)
            return result

        return wrapped

    monkeypatch.setattr(inbox_worker, "perf_counter", lambda: elapsed_ms / 1000)
    monkeypatch.setattr(inbox_worker, "_live", timed(inbox_worker._live, "lock", 40))
    monkeypatch.setattr(
        recognition_matches,
        "match_recognized_candidates",
        timed(recognition_matches.match_recognized_candidates, "match", 25),
    )
    monkeypatch.setattr(inbox_worker, "_finish", timed(inbox_worker._finish, "finish", 30))
    monkeypatch.setattr(inbox, "audit", timed(inbox.audit, "audit", 80))

    def committed(_session):
        advance("commit", 120)

    # sessions.begin() 由 SessionTransaction 提交：事件覆盖真实提交边界，
    # 只 patch Session.commit 会漏掉 worker 的提交耗时。
    event.listen(Session, "after_commit", committed)
    try:
        with caplog.at_level(logging.INFO, logger="app.inbox_worker"):
            assert work(postgres_database, cloud, storage)
    finally:
        event.remove(Session, "after_commit", committed)

    message = next(
        record.getMessage()
        for record in caplog.records
        if record.name == "app.inbox_worker" and "inbox.recognize.timing" in record.getMessage()
    )
    fields = dict(part.split("=", 1) for part in message.split()[2:])
    assert phases[-5:] == ["lock", "match", "finish", "audit", "commit"]
    assert float(fields["match_ms"]) == 25
    assert float(fields["persist_ms"]) == 40 + 30 + 80 + 120


def test_recognition_result_carries_item_category_for_new_rows(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    product(client, category_major="硬盘")
    row, _, _ = receive(client, postgres_database, storage, recognize=True)

    class CategorizedVision(Vision):
        async def recognize_pn(self, data, content_type, *, categories=()):
            self.seen_categories = tuple(categories)
            return VisionResult(
                [VisionCandidate("LABEL-123", 0.9)],
                item_category="硬盘",
                category_confidence=0.8,
            )

    from app.inbox_worker import recover_one

    vision = CategorizedVision()
    for _ in range(3):
        assert recover_one(postgres_database.sessions, cloud, storage, vision=vision)
    assert vision.seen_categories == ("硬盘",)
    current = item(client, row["id"])
    assert current["recognition_status"] == "done"
    assert current["recognition_item_category"] == "硬盘"
    assert current["recognition_category_confidence"] == 0.8
    assert current["candidates"][0]["raw_pn"] == "LABEL-123"


def test_recognition_persists_candidate_list_rollback_compatible(
    login_client, postgres_database, storage, cloud
):
    """回退到 2048fe9 时旧版按 list[RecognizedCandidate] 校验候选：写入必须
    保持 JSON 数组，品类等额外字段可被旧模型忽略，否则收件箱列表/抽屉 500。
    exact 候选的嵌套 pn 也要过旧 MatchedPn 形状（五字段全必填）。"""
    client = login_client()
    product(client, category_major="硬盘")
    row, _, _ = receive(client, postgres_database, storage, recognize=True)

    class CategorizedVision(Vision):
        async def recognize_pn(self, data, content_type, *, categories=()):
            return VisionResult(
                [VisionCandidate("EXISTING", 0.95), VisionCandidate("LABEL-123", 0.9)],
                item_category="硬盘",
                category_confidence=0.8,
            )

    from app.inbox_worker import recover_one

    vision = CategorizedVision()
    for _ in range(3):
        assert recover_one(postgres_database.sessions, cloud, storage, vision=vision)
    with postgres_database.sessions() as session:
        stored = session.get(ImageInbox, UUID(row["id"])).candidates
    # worker 写入的是 list；品类挂在每个候选元素上（所有元素一致）。
    assert isinstance(stored, list) and len(stored) == 2
    assert all(element["item_category"] == "硬盘" for element in stored)
    assert all(element["category_confidence"] == 0.8 for element in stored)
    # 只含 2048fe9 旧字段的本地模型（不 import 现版，防止形状随后续改动漂移）：
    # 钉住回退后新写入数据仍可被旧 schema 解析，含嵌套 pn 的 exact 形状。
    from typing import Literal

    from pydantic import BaseModel

    class RollbackPn(BaseModel):
        id: UUID
        pn_display: str
        pn_norm: str
        brand: str
        category_major: str

    class RollbackCandidate(BaseModel):
        raw_pn: str
        pn_norm: str
        confidence: float
        pn: RollbackPn | None = None
        match_type: Literal["exact", "similar", "new"] = "new"

    class RollbackItem(BaseModel):
        candidates: list[RollbackCandidate]

    parsed = RollbackItem.model_validate({"candidates": stored})
    by_norm = {candidate.pn_norm: candidate for candidate in parsed.candidates}
    assert by_norm["EXISTING"].match_type == "exact"
    assert by_norm["EXISTING"].pn is not None
    assert by_norm["EXISTING"].pn.pn_norm == "EXISTING"
    assert isinstance(by_norm["EXISTING"].pn.brand, str)
    assert by_norm["LABEL-123"].match_type == "new"
    assert by_norm["LABEL-123"].pn is None


def test_recognition_without_candidates_drops_item_category(
    login_client, postgres_database, storage, cloud
):
    """无候选时品类无处可存（元素承载品类的取舍）：前端此时不显示「识别物品」。"""
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage, recognize=True)

    class EmptyVision(Vision):
        async def recognize_pn(self, data, content_type, *, categories=()):
            return VisionResult([], item_category="硬盘", category_confidence=0.9)

    from app.inbox_worker import recover_one

    vision = EmptyVision()
    for _ in range(3):
        assert recover_one(postgres_database.sessions, cloud, storage, vision=vision)
    with postgres_database.sessions() as session:
        assert session.get(ImageInbox, UUID(row["id"])).candidates == []
    current = item(client, row["id"])
    assert current["recognition_item_category"] is None
    assert current["recognition_category_confidence"] is None


def test_legacy_list_candidates_still_serialize_without_category(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage, recognize=True)
    for _ in range(3):
        assert work(postgres_database, cloud, storage)
    # 旧版本写入的纯列表结构：读取端按无品类兼容，不报错不丢候选。
    with postgres_database.sessions() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        record.candidates = [
            {"raw_pn": "LABEL-123", "pn_norm": "LABEL-123", "confidence": 0.9, "match_type": "new"}
        ]
        session.commit()
    current = item(client, row["id"])
    assert current["candidates"][0]["raw_pn"] == "LABEL-123"
    assert current["recognition_item_category"] is None
    assert current["recognition_category_confidence"] is None


def test_deformed_dict_candidates_serialize_defensively(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage, recognize=True)
    for _ in range(3):
        assert work(postgres_database, cloud, storage)
    # 手工改库或损坏数据可能产生缺 items、items 非列表、品类字段类型错误的
    # 半写 dict；读取端必须降级为空候选/空品类而不是 500。
    with postgres_database.sessions() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        record.candidates = {
            "item_category": "硬盘",
            "category_confidence": True,
            "items": "not-a-list",
        }
        session.commit()
    current = item(client, row["id"])
    assert current["candidates"] == []
    assert current["recognition_item_category"] == "硬盘"
    # bool 是 int 子类，不能把 JSONB true 展示成“置信度 100%”。
    assert current["recognition_category_confidence"] is None


def test_concurrent_claimers_do_not_duplicate_copy_or_inbox(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: work(postgres_database, cloud, storage), range(2)))
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(ImageInbox)) == 1
        assert session.scalar(select(InboxJob).where(InboxJob.kind == "receive")).status == "done"
    assert item(client, row["id"])["status"] == "ready"


def test_resumable_source_is_pinned_until_ready_and_old_cancel_is_refused(
    login_client, postgres_database, storage, cloud
):
    from test_resumable_upload import finish, initialize, send_part

    from app.models import ResumableUpload
    from app.services.resumable import cleanup_one

    client = login_client()
    stream = BytesIO()
    PillowImage.new("RGB", (12, 12), "blue").save(stream, "PNG")
    data = stream.getvalue()
    upload, _ = initialize(client, size=len(data))
    send_part(client, storage, upload, 1, data)
    assert finish(client, upload).status_code == 200
    response = client.post("/api/inbox", json={"upload_id": upload["upload_id"]})
    assert response.status_code == 202
    identifier = UUID(upload["upload_id"])
    assert client.delete(f"/api/uploads/{identifier}/resumable").status_code == 409
    with postgres_database.sessions.begin() as session:
        ticket = session.get(UploadSession, identifier)
        ticket.expires_at = now_utc() - timedelta(seconds=1)
        source = ticket.staging_key
    assert not cleanup_one(postgres_database.sessions, storage)
    assert client.get(f"/api/uploads/{identifier}/resumable").json()["status"] == "completed"
    assert client.post(f"/api/uploads/{identifier}/complete").json()["status"] == "completed"
    assert client.post(f"/api/uploads/{identifier}/parts/1/sign").status_code == 410
    assert source in storage.objects
    # 接收提交已存在，过了会话24h依然可幂等重查，不另造票据。
    assert (
        client.post("/api/inbox", json={"upload_id": str(identifier)}).json()["id"]
        == response.json()["id"]
    )
    assert work(postgres_database, cloud, storage)
    assert cleanup_one(postgres_database.sessions, storage)
    assert source not in storage.objects
    with postgres_database.sessions() as session:
        assert session.get(ResumableUpload, identifier).cleaned_at is not None
        record = session.get(ImageInbox, UUID(response.json()["id"]))
        assert storage.objects[record.durable_key] == data


def test_unknown_archive_copy_result_retries_same_image_and_number(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    client = login_client()
    pn = product(client)
    row, _, _ = receive(client, postgres_database, storage, target_pn_id=pn)
    assert work(postgres_database, cloud, storage)
    original = cloud.copy

    def lost(*args, **kwargs):
        original(*args, **kwargs)
        raise StorageUnavailable("unknown completed copy")

    monkeypatch.setattr(cloud, "copy", lost)
    assert work(postgres_database, cloud, storage)
    with postgres_database.sessions.begin() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        image_id = record.image_id
        assert session.get(Image, image_id).status == "processing"
        session.scalar(select(InboxJob).where(InboxJob.kind == "archive")).available_at = now_utc()
    monkeypatch.setattr(cloud, "copy", original)
    assert work(postgres_database, cloud, storage)
    current = item(client, row["id"])
    assert current["status"] == "assigned" and current["image_id"] == str(image_id)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.get(PN, UUID(pn)).next_image_no == 2


def test_same_content_two_inboxes_converges_one_gallery_under_concurrency(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    pn = product(client)
    rows = [receive(client, postgres_database, storage, target_pn_id=pn)[0] for _ in range(2)]
    for _ in range(2):
        assert work(postgres_database, cloud, storage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: work(postgres_database, cloud, storage), range(2)))
    outcomes = [item(client, row["id"]) for row in rows]
    assert all(outcome["status"] == "assigned" for outcome in outcomes)
    assert len({outcome["image_id"] for outcome in outcomes}) == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.get(PN, UUID(pn)).gallery_revision == 1
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0


def test_deleted_while_receiving_prevents_late_ready_but_retains_copy(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    client = login_client()
    row, _, _ = receive(client, postgres_database, storage)
    original = cloud.copy

    def delete_before_return(*args, **kwargs):
        original(*args, **kwargs)
        current = item(client, row["id"])
        response = client.delete(
            f"/api/inbox/{row['id']}", params={"expected_revision": current["revision"]}
        )
        assert response.status_code == 200

    monkeypatch.setattr(cloud, "copy", delete_before_return)
    assert work(postgres_database, cloud, storage)
    assert item(client, row["id"])["status"] == "deleted"
    with postgres_database.sessions() as session:
        record = session.get(ImageInbox, UUID(row["id"]))
        assert record.durable_key in storage.objects
        assert (
            session.scalar(select(InboxJob).where(InboxJob.kind == "receive")).status == "cancelled"
        )


def test_missing_source_is_explicit_failed_not_false_ready(
    login_client, postgres_database, storage, cloud
):
    client = login_client()
    upload, _, _ = ticket(client, postgres_database, storage, put=False)
    response = client.post("/api/inbox", json={"upload_id": upload})
    assert response.status_code == 202
    assert work(postgres_database, cloud, storage)
    row = item(client, response.json()["id"])
    assert (
        row["status"] == "failed" and row["error_code"] == "source_missing" and row["url"] is None
    )


@pytest.mark.parametrize("new_pn", ["ß" * 256, "bad\x00pn"])
def test_new_pn_invalid_normalized_identity_rejected(login_client, new_pn):
    response = login_client().post(
        f"/api/inbox/{uuid4()}/confirm",
        json={
            "expected_revision": 0,
            "idempotency_key": str(uuid4()),
            "new_pn": new_pn,
        },
    )
    assert response.status_code == 422


def test_client_order_is_preserved_when_upload_completion_is_out_of_order(
    login_client, postgres_database, storage
):
    client = login_client()
    group = str(uuid4())
    for order in (2, 0, 1):
        receive(client, postgres_database, storage, group_id=group, client_order=order)
    rows = client.get("/api/inbox", params={"group_id": group}).json()["items"]
    assert [row["client_order"] for row in rows] == [0, 1, 2]
    assert (
        client.post(
            "/api/inbox",
            json={"upload_id": rows[0]["upload_id"], "group_id": group, "client_order": 1},
        ).status_code
        == 409
    )


def test_two_slow_recognitions_do_not_block_receiving_and_fixed_target_archive(
    login_client, postgres_database, storage, cloud
):
    from threading import Condition, Event
    from time import monotonic, sleep

    from app.inbox_worker import InboxPool

    entered = Condition()
    release = Event()
    started = []

    class SlowVision:
        async def recognize_pn(self, *args, **kwargs):
            with entered:
                started.append(1)
                entered.notify_all()
            assert release.wait(10)
            return VisionResult([])

    client = login_client()
    pn = product(client)
    for _ in range(3):
        receive(client, postgres_database, storage, recognize=True)
        assert recover_one(postgres_database.sessions, cloud, storage, kinds=("receive",))
    pool = InboxPool(postgres_database.sessions, cloud, storage, vision=SlowVision()).start()
    try:
        with entered:
            assert entered.wait_for(lambda: len(started) == 2, timeout=5)
        incoming, _, _ = receive(client, postgres_database, storage, target_pn_id=pn)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            current = item(client, incoming["id"])
            if current["status"] == "assigned":
                break
            sleep(0.03)
        assert current["status"] == "assigned"
        assert len(started) == 2  # 第三个识别仍排队；两张慢图没有阻塞收件/归档。
        with postgres_database.sessions() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(InboxJob)
                    .where(InboxJob.kind == "recognize", InboxJob.status == "running")
                )
                == 2
            )
    finally:
        pool.stop_claiming()
        release.set()
        pool.close()
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(InboxJob).where(InboxJob.status == "running")
            )
            == 0
        )


@pytest.mark.parametrize("winner", ["inbox", "alias"])
def test_confirmation_and_alias_prepare_serialize_on_target_pn(
    login_client, postgres_database, storage, cloud, users, monkeypatch, winner
):
    from threading import Event

    from fastapi import HTTPException
    from test_alias_merges import payload as merge_payload
    from test_alias_merges import product as idle_product

    from app.alias_schemas import MergeCreate
    from app.inbox_schemas import InboxConfirm
    from app.models import PnMergeReservation
    from app.services import alias_merges, inbox

    client = login_client()
    source = idle_product(client, "INBOX-ALIAS-SOURCE")
    target = idle_product(client, "INBOX-ALIAS-TARGET")
    photo, _, _ = receive(client, postgres_database, storage)
    assert work(postgres_database, cloud, storage)
    photo = item(client, photo["id"])
    merge = MergeCreate(**merge_payload(client, source, target))
    confirmation = InboxConfirm(
        expected_revision=photo["revision"], idempotency_key=uuid4(), pn_id=source["id"]
    )
    locked, release, competing = Event(), Event(), Event()
    original_lock = inbox.lock_pn
    original_settled = alias_merges._assert_images_settled

    def pause_inbox(*args):
        pn = original_lock(*args)
        if winner == "inbox":
            locked.set()
            assert release.wait(5)
        return pn

    def pause_alias(*args):
        original_settled(*args)
        if winner == "alias":
            locked.set()
            assert release.wait(5)

    monkeypatch.setattr(inbox, "lock_pn", pause_inbox)
    monkeypatch.setattr(alias_merges, "_assert_images_settled", pause_alias)

    def run(kind):
        if kind != winner:
            competing.set()
        with postgres_database.sessions() as session:
            try:
                if kind == "inbox":
                    inbox.confirm(session, UUID(photo["id"]), users["admin"].id, confirmation)
                else:
                    alias_merges.prepare_merge(session, merge, users["admin"].id)
                return "ok"
            except HTTPException as error:
                assert error.status_code == 409
                return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, winner)
        assert locked.wait(5)
        second = pool.submit(run, "alias" if winner == "inbox" else "inbox")
        assert competing.wait(5)
        release.set()
        assert first.result(timeout=5) == "ok"
        assert second.result(timeout=5) == "blocked"
    with postgres_database.sessions() as session:
        row = session.get(ImageInbox, UUID(photo["id"]))
        if winner == "inbox":
            assert row.status == "assigning"
            assert session.get(PnMergeReservation, UUID(source["id"])) is None
        else:
            assert row.status == "ready" and row.assignment_key is None
            assert session.get(PnMergeReservation, UUID(source["id"])) is not None


def test_finished_inbox_does_not_leave_original_bound_ticket_busy_for_24h(
    login_client, postgres_database, storage, cloud
):
    from test_alias_merges import product as idle_product

    from app.services.alias_merges import _active_work, _assert_images_settled

    client = login_client()
    pn = idle_product(client, "BOUND-INBOX")
    photo, _, _ = receive(client, postgres_database, storage, target_pn_id=pn["id"])
    with postgres_database.sessions() as session:
        assert _active_work(session, [UUID(pn["id"])])
    assert work(postgres_database, cloud, storage)
    assert work(postgres_database, cloud, storage)
    assert item(client, photo["id"])["status"] == "assigned"
    # 正常图库缩略图仍应阻挡合并，先完成该真实后台任务再检查旧票据不伪忙。
    from app.worker import run_once

    for _ in range(6):
        if not run_once(postgres_database.sessions, storage, cloud):
            break
    with postgres_database.sessions() as session:
        assert session.get(UploadSession, UUID(photo["upload_id"])).expires_at > now_utc()
        assert not _active_work(session, [UUID(pn["id"])])
        _assert_images_settled(session, [UUID(pn["id"])])


def test_other_staff_cannot_delete_live_claim_without_explicit_takeover(
    login_client, postgres_database, storage
):
    owner, other = login_client(), login_client("staff")
    photo, _, _ = receive(owner, postgres_database, storage)
    claimed = owner.post(
        f"/api/inbox/{photo['id']}/claim", json={"expected_revision": photo["revision"]}
    ).json()
    denied = other.delete(
        f"/api/inbox/{photo['id']}", params={"expected_revision": claimed["revision"]}
    )
    assert denied.status_code == 409
    assert item(owner, photo["id"])["status"] == "receiving"
    takeover = other.post(
        f"/api/inbox/{photo['id']}/claim",
        json={"expected_revision": claimed["revision"], "take_over": True},
    )
    assert takeover.status_code == 200
    # 原上传者（管理员）也需要先接手，不能以上传所有权绕过共享认领。
    assert (
        owner.delete(
            f"/api/inbox/{photo['id']}", params={"expected_revision": takeover.json()["revision"]}
        ).status_code
        == 409
    )
    removed = other.delete(
        f"/api/inbox/{photo['id']}", params={"expected_revision": takeover.json()["revision"]}
    )
    assert removed.status_code == 200 and removed.json()["status"] == "deleted"


def test_crashed_attempts_stop_at_budget_without_sixth_cloud_call_and_explicit_retry(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    from app.inbox_worker import MAX_ATTEMPTS

    client = login_client()
    photo, _, _ = receive(client, postgres_database, storage)
    with postgres_database.sessions.begin() as session:
        job = session.scalar(select(InboxJob).where(InboxJob.kind == "receive"))
        job.status = "running"
        job.attempts = MAX_ATTEMPTS
        job.lease_token = uuid4()
        job.lease_until = now_utc() - timedelta(seconds=1)
    original = cloud.inspect

    def forbidden(*_):
        pytest.fail("不能在崩溃预算耗尽后发第六次云调用")

    monkeypatch.setattr(cloud, "inspect", forbidden)
    assert not work(postgres_database, cloud, storage)
    failed = item(client, photo["id"])
    assert failed["status"] == "failed" and failed["error_code"] == "retry_exhausted"
    with postgres_database.sessions() as session:
        job = session.scalar(select(InboxJob).where(InboxJob.kind == "receive"))
        assert job.attempts == MAX_ATTEMPTS and job.lease_token is None
    retried = client.post(
        f"/api/inbox/{photo['id']}/retry", json={"expected_revision": failed["revision"]}
    )
    assert retried.status_code == 202
    monkeypatch.setattr(cloud, "inspect", original)
    assert work(postgres_database, cloud, storage)
    assert item(client, photo["id"])["status"] == "ready"


def _existing_candidate(database, storage, cloud, pn_id, source, data):
    from app.services.gallery import lock_pn
    from app.services.registration import publish_remote_image, reserve_remote_image

    info = cloud.inspect(source, "image/png")
    with database.sessions.begin() as session:
        pn = lock_pn(session, UUID(pn_id))
        image, _ = reserve_remote_image(
            session,
            pn,
            info,
            actor_id=None,
            source="crawl",
            source_url="https://example.com/exact-product",
        )
        storage.put_if_absent(image.oss_key, data, "image/png")
        publish_remote_image(session, pn, image, actor_id=None, status="candidate")
        return image.id, pn.gallery_revision


def test_human_inbox_confirmation_promotes_existing_candidate_once_with_original_source(
    login_client, postgres_database, storage, cloud
):
    from app.models import AuditLog

    uploader, staff = login_client(), login_client("staff")
    pn_id = product(uploader)
    photo, source, data = receive(uploader, postgres_database, storage)
    image_id, revision = _existing_candidate(postgres_database, storage, cloud, pn_id, source, data)
    assert work(postgres_database, cloud, storage)
    photo = item(staff, photo["id"])
    payload = dict(expected_revision=photo["revision"], idempotency_key=str(uuid4()), pn_id=pn_id)
    assert staff.post(f"/api/inbox/{photo['id']}/confirm", json=payload).status_code == 202
    assert work(postgres_database, cloud, storage)
    result = item(staff, photo["id"])
    assert result["status"] == "assigned" and result["image_id"] == str(image_id)
    assert staff.post(f"/api/inbox/{photo['id']}/confirm", json=payload).status_code == 202
    with postgres_database.sessions() as session:
        image = session.get(Image, image_id)
        pn = session.get(PN, UUID(pn_id))
        assert image.status == "gallery" and pn.has_image
        assert image.source == "crawl" and image.source_url == "https://example.com/exact-product"
        assert pn.gallery_revision == revision + 1 and pn.next_image_no == 2
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0
        audits = list(session.scalars(select(AuditLog).where(AuditLog.action == "image_promote")))
        assert len(audits) == 1 and str(audits[0].actor_id) == result["classified_by"]["id"]
        assert audits[0].detail["inbox_id"] == photo["id"]
        assigned = session.scalar(select(AuditLog).where(AuditLog.action == "inbox.assigned"))
        assert assigned.detail["duplicate"] is True and assigned.detail["promoted"] is True


def test_late_inbox_archive_does_not_restore_candidate_deleted_after_confirmation(
    login_client, postgres_database, storage, cloud, monkeypatch
):
    client = login_client()
    pn_id = product(client)
    photo, source, data = receive(client, postgres_database, storage)
    image_id, revision = _existing_candidate(postgres_database, storage, cloud, pn_id, source, data)
    assert work(postgres_database, cloud, storage)
    photo = item(client, photo["id"])
    response = client.post(
        f"/api/inbox/{photo['id']}/confirm",
        json={
            "expected_revision": photo["revision"],
            "idempotency_key": str(uuid4()),
            "pn_id": pn_id,
        },
    )
    assert response.status_code == 202
    original = cloud.copy

    def delete_during_copy(*args, **kwargs):
        original(*args, **kwargs)
        deleted = client.delete(f"/api/images/{image_id}", headers={"If-Match": f'"{revision}"'})
        assert deleted.status_code == 204

    monkeypatch.setattr(cloud, "copy", delete_during_copy)
    assert work(postgres_database, cloud, storage)
    result = item(client, photo["id"])
    assert result["status"] == "failed" and result["error_code"] == "conflict"
    with postgres_database.sessions() as session:
        assert session.get(Image, image_id).status == "deleted"
        pn = session.get(PN, UUID(pn_id))
        assert not pn.has_image and pn.gallery_revision == revision + 1
