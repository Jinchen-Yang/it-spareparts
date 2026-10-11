"""真实数据库状态机与内存 OSS：只传合成图片，不访问外网。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from threading import Event
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.main import create_app
from app.models import PN, Image, ResumableUpload, UploadSession, now_utc
from app.services.alias_merges import _active_work
from app.services.cloud_images import FakeCloudImages
from app.services.resumable import PART_SIZE, cleanup_one
from app.services.storage import MemoryStorage, MultipartPart, StorageUnavailable


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage):
    return create_app(
        postgres_settings,
        database=postgres_database,
        storage=storage,
        cloud_images=FakeCloudImages(storage),
    )


def initialize(client, size=PART_SIZE + 7, **fields):
    payload = {
        "filename": "synthetic.png",
        "bytes": size,
        "content_type": "image/png",
        "client_request_id": str(uuid4()),
        **fields,
    }
    response = client.post("/api/uploads/resumable", json=payload)
    assert response.status_code == 200, response.text
    return response.json(), payload


def send_part(client, storage, upload, number, data):
    response = client.post(f"/api/uploads/{upload['upload_id']}/parts/{number}/sign")
    assert response.status_code == 200, response.text
    signed = response.json()
    assert signed["headers"] == {"Content-Type": "application/octet-stream"}
    params = parse_qs(urlsplit(signed["url"]).query)
    storage.accept_part(params["token"][0], params["signature"][0], data)


def finish(client, upload):
    return client.post(f"/api/uploads/{upload['upload_id']}/complete")


def test_resume_uses_remote_parts_and_merges_exact_bytes(login_client, storage):
    client = login_client()
    upload, _ = initialize(client)
    assert upload["part_size"] == PART_SIZE and upload["status"] == "uploading"
    send_part(client, storage, upload, 1, b"a" * PART_SIZE)
    current = client.get(f"/api/uploads/{upload['upload_id']}/resumable").json()
    assert [(part["part_number"], part["size_bytes"]) for part in current["parts"]] == [
        (1, PART_SIZE)
    ]
    assert finish(client, upload).status_code == 409
    send_part(client, storage, upload, 2, b"lastone")
    done = finish(client, upload)
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert list(storage.objects.values()) == [b"a" * PART_SIZE + b"lastone"]
    assert finish(client, upload).json() == done.json()
    assert client.post(f"/api/uploads/{upload['upload_id']}/parts/1/sign").status_code == 409


def test_init_is_user_bound_idempotent_and_payload_bound(login_client, postgres_database, storage):
    client = login_client()
    upload, payload = initialize(client)
    assert client.post("/api/uploads/resumable", json=payload).json() == upload
    for key, value in [("bytes", 20), ("filename", "other.png"), ("content_type", "image/jpeg")]:
        assert (
            client.post("/api/uploads/resumable", json={**payload, key: value}).status_code == 409
        )
    other = login_client("staff")
    path = f"/api/uploads/{upload['upload_id']}"
    assert other.get(path + "/resumable").status_code == 403
    assert other.post(path + "/parts/1/sign").status_code == 403
    assert other.post(path + "/complete").status_code == 403
    assert other.delete(path + "/resumable").status_code == 403
    second = other.post("/api/uploads/resumable", json=payload)
    assert second.status_code == 200 and second.json()["upload_id"] != upload["upload_id"]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(UploadSession)) == 2
    assert len(storage.multipart) == 2


@pytest.mark.parametrize("size", [0, 20 * PART_SIZE + 1])
def test_resumable_size_limits(login_client, size):
    response = login_client().post(
        "/api/uploads/resumable",
        json={
            "filename": "x.png",
            "bytes": size,
            "content_type": "image/png",
            "client_request_id": str(uuid4()),
        },
    )
    assert response.status_code == 422


def test_bad_part_number_or_remote_etag_is_rejected(login_client, storage, monkeypatch):
    client = login_client()
    upload, _ = initialize(client, size=3)
    for number in [0, -1, 2, 21]:
        assert (
            client.post(f"/api/uploads/{upload['upload_id']}/parts/{number}/sign").status_code
            == 422
        )
    for part in [
        MultipartPart(1, "bad", 3),
        MultipartPart(1, "a" * 32, 4),
        MultipartPart(2, "a" * 32, 3),
    ]:
        monkeypatch.setattr(storage, "list_parts", lambda *args: [part])
        assert finish(client, upload).status_code == 422
    assert not storage.objects


def test_initialize_and_complete_lost_responses_are_recoverable(login_client, storage, monkeypatch):
    client = login_client()
    payload = {
        "filename": "x.png",
        "bytes": 3,
        "content_type": "image/png",
        "client_request_id": str(uuid4()),
    }
    original_start = storage.start_multipart

    def lost_start(*args):
        original_start(*args)
        raise StorageUnavailable("初始化响应丢失")

    monkeypatch.setattr(storage, "start_multipart", lost_start)
    assert client.post("/api/uploads/resumable", json=payload).status_code == 503
    monkeypatch.setattr(storage, "start_multipart", original_start)
    upload = client.post("/api/uploads/resumable", json=payload).json()
    assert len(storage.multipart) == 1
    send_part(client, storage, upload, 1, b"abc")
    original_complete = storage.complete_multipart

    def lost_complete(*args):
        original_complete(*args)
        raise StorageUnavailable("合并响应丢失")

    monkeypatch.setattr(storage, "complete_multipart", lost_complete)
    assert finish(client, upload).json()["status"] == "completed"
    assert list(storage.objects.values()) == [b"abc"]


def test_complete_does_not_hold_database_locks_and_rejects_concurrent_cancel(
    login_client, postgres_database, storage, monkeypatch
):
    client, concurrent = login_client(), login_client()
    upload, _ = initialize(client, size=3)
    send_part(client, storage, upload, 1, b"abc")
    entered, release = Event(), Event()
    original = storage.complete_multipart

    def waiting(*args):
        with postgres_database.sessions.begin() as session:
            session.scalar(
                select(UploadSession)
                .where(UploadSession.id == UUID(upload["upload_id"]))
                .with_for_update(nowait=True)
            )
            session.scalar(
                select(ResumableUpload)
                .where(ResumableUpload.upload_id == UUID(upload["upload_id"]))
                .with_for_update(nowait=True)
            )
        entered.set()
        assert release.wait(10)
        original(*args)

    monkeypatch.setattr(storage, "complete_multipart", waiting)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(finish, client, upload)
        try:
            assert entered.wait(10)
            assert finish(concurrent, upload).status_code == 409
            assert (
                concurrent.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code
                == 409
            )
            assert (
                concurrent.get(f"/api/uploads/{upload['upload_id']}/resumable").json()["status"]
                == "completing"
            )
        finally:
            release.set()
        assert future.result(timeout=10).json()["status"] == "completed"


def test_cancel_and_expiry_cleanup_only_touch_new_multipart(
    login_client, postgres_database, storage
):
    client = login_client()
    upload, _ = initialize(client)
    send_part(client, storage, upload, 1, b"a" * PART_SIZE)
    assert client.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code == 204
    assert client.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code == 204
    assert (
        client.get(f"/api/uploads/{upload['upload_id']}/resumable").json()["status"] == "cancelled"
    )
    assert not storage.multipart
    expired, _ = initialize(client)
    old = client.post(
        "/api/uploads/sign",
        json={"filename": "legacy.png", "bytes": 1, "content_type": "image/png"},
    ).json()
    storage.accept_upload(old["fields"], b"a", "image/png")
    with postgres_database.sessions.begin() as session:
        for identifier in [expired["upload_id"], old["upload_id"]]:
            session.get(UploadSession, UUID(identifier)).expires_at = now_utc() - timedelta(
                seconds=1
            )
    assert (
        client.get(f"/api/uploads/{expired['upload_id']}/resumable").json()["status"] == "expired"
    )
    assert client.post(f"/api/uploads/{expired['upload_id']}/parts/1/sign").status_code == 410
    assert cleanup_one(postgres_database.sessions, storage)
    assert not storage.multipart and list(storage.objects.values()) == [b"a"]
    assert not cleanup_one(postgres_database.sessions, storage)


def test_completed_multipart_uses_existing_registration_idempotency(
    login_client, storage, postgres_database
):
    client = login_client()
    output = BytesIO()
    PillowImage.new("RGB", (32, 32), "red").save(output, format="PNG")
    data = output.getvalue()
    pn = client.post("/api/pn", json={"pn_display": "MULTIPART-PN"}).json()
    upload, _ = initialize(client, size=len(data), pn_id=pn["id"])
    registration = {"upload_id": upload["upload_id"], "pn_id": pn["id"], "source": "upload"}
    assert client.post("/api/images", json=registration).status_code == 409
    send_part(client, storage, upload, 1, data)
    assert finish(client, upload).status_code == 200
    first = client.post("/api/images", json=registration)
    second = client.post("/api/images", json=registration)
    assert first.status_code == 201 and second.status_code == 200
    assert first.json()["image"]["id"] == second.json()["image"]["id"]
    assert client.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code == 409
    with postgres_database.sessions.begin() as session:
        session.get(UploadSession, UUID(upload["upload_id"])).expires_at = now_utc() - timedelta(
            seconds=1
        )
        assert session.scalar(select(func.count()).select_from(Image)) == 1
    assert (
        client.get(f"/api/uploads/{upload['upload_id']}/resumable").json()["status"] == "completed"
    )
    assert client.post("/api/images", json=registration).status_code == 200
    # 即使初始化曾产生未记录 uploadId，到期也会清理同一随机 key 的残留分片。
    with postgres_database.sessions() as session:
        key = session.get(UploadSession, UUID(upload["upload_id"])).staging_key
    storage.start_multipart(key, "image/png", "a" * 64)
    assert cleanup_one(postgres_database.sessions, storage)
    assert not storage.multipart
    assert (
        client.get(f"/api/uploads/{upload['upload_id']}/resumable").json()["status"] == "completed"
    )
    assert client.post("/api/images", json=registration).status_code == 200


def test_cancel_during_image_inspection_cannot_publish(
    login_client, storage, postgres_database, test_app, monkeypatch
):
    client = login_client()
    output = BytesIO()
    PillowImage.new("RGB", (32, 32), "green").save(output, format="PNG")
    data = output.getvalue()
    pn = client.post("/api/pn", json={"pn_display": "CANCEL-PN"}).json()
    upload, _ = initialize(client, size=len(data), pn_id=pn["id"])
    send_part(client, storage, upload, 1, data)
    assert finish(client, upload).status_code == 200
    original = test_app.state.cloud_images.inspect

    def inspect_then_cancel(*args):
        result = original(*args)
        assert client.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code == 204
        return result

    monkeypatch.setattr(test_app.state.cloud_images, "inspect", inspect_then_cancel)
    response = client.post(
        "/api/images",
        json={"upload_id": upload["upload_id"], "pn_id": pn["id"], "source": "upload"},
    )
    assert response.status_code == 409
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 0


def test_get_recovers_complete_after_both_complete_and_head_responses_were_lost(
    login_client, storage, monkeypatch
):
    client = login_client()
    upload, _ = initialize(client, size=3)
    send_part(client, storage, upload, 1, b"abc")
    original_complete, original_head = storage.complete_multipart, storage.head

    def lost(*args):
        original_complete(*args)
        monkeypatch.setattr(
            storage, "head", lambda *args: (_ for _ in ()).throw(StorageUnavailable("HEAD暂不可用"))
        )
        raise StorageUnavailable("合并响应丢失")

    monkeypatch.setattr(storage, "complete_multipart", lost)
    assert finish(client, upload).status_code == 503
    monkeypatch.setattr(storage, "head", original_head)
    response = client.get(f"/api/uploads/{upload['upload_id']}/resumable")
    assert response.status_code == 200 and response.json()["status"] == "completed"
    assert len(response.json()["parts"]) == 1


def test_cancelled_multipart_releases_alias_merge_but_active_and_legacy_uploads_do_not(
    login_client, postgres_database, users, storage
):
    client = login_client()
    with postgres_database.sessions.begin() as session:
        source, target = [
            PN(pn_norm=name, pn_display=name, created_by=users["admin"].id)
            for name in ["MERGE-SOURCE", "MERGE-TARGET"]
        ]
        session.add_all([source, target])
    upload, _ = initialize(client, size=3, pn_id=str(source.id))
    with postgres_database.sessions() as session:
        assert _active_work(session, [source.id])
    send_part(client, storage, upload, 1, b"abc")
    assert finish(client, upload).status_code == 200
    with postgres_database.sessions() as session:
        assert _active_work(session, [source.id]), "完成但未登记的票据仍保护目标 PN"
    assert client.delete(f"/api/uploads/{upload['upload_id']}/resumable").status_code == 204
    with postgres_database.sessions() as session:
        assert not _active_work(session, [source.id])
    pair = {"source_pn_id": str(source.id), "target_pn_id": str(target.id)}
    preview = client.post("/api/alias-merges/preview", json=pair)
    response = client.post(
        "/api/alias-merges",
        json={
            **pair,
            "version_token": preview.json()["version_token"],
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    with postgres_database.sessions.begin() as session:
        legacy = UploadSession(
            user_id=users["admin"].id,
            target_pn_id=source.id,
            staging_key=f"uploads/legacy/{uuid4()}",
            filename="old.png",
            bytes=1,
            content_type="image/png",
            expires_at=now_utc() + timedelta(minutes=10),
        )
        session.add(legacy)
    with postgres_database.sessions() as session:
        assert _active_work(session, [source.id]), "旧单次上传票据仍阻塞合并"


@pytest.mark.parametrize("lost_response", [False, True])
def test_late_initialize_after_cancel_remains_retryable_for_cleanup(
    login_client, postgres_database, storage, monkeypatch, lost_response
):
    client, other = login_client(), login_client()
    entered, release = Event(), Event()
    original = storage.start_multipart

    def delayed(*args):
        entered.set()
        assert release.wait(10)
        result = original(*args)
        if lost_response:
            raise StorageUnavailable("迟到的初始化响应丢失")
        return result

    monkeypatch.setattr(storage, "start_multipart", delayed)
    payload = {
        "filename": "late.png",
        "bytes": 3,
        "content_type": "image/png",
        "client_request_id": str(uuid4()),
    }
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, "/api/uploads/resumable", json=payload)
        try:
            assert entered.wait(10)
            with postgres_database.sessions.begin() as session:
                upload = session.scalar(select(ResumableUpload))
                identifier = upload.upload_id
                upload.lease_until = now_utc() - timedelta(seconds=1)
            assert other.delete(f"/api/uploads/{identifier}/resumable").status_code == 204
        finally:
            release.set()
        assert future.result(timeout=10).status_code == (503 if lost_response else 409)
    with postgres_database.sessions() as session:
        upload = session.get(ResumableUpload, identifier)
        assert upload.status == "cancelling" and upload.cleaned_at is None
    assert len(storage.multipart) == 1
    original_abort = storage.abort_multipart

    def unavailable(*args):
        raise StorageUnavailable("清理暂时失败")

    monkeypatch.setattr(storage, "abort_multipart", unavailable)
    assert cleanup_one(postgres_database.sessions, storage)
    with postgres_database.sessions.begin() as session:
        upload = session.get(ResumableUpload, identifier)
        assert upload.cleaned_at is None
        upload.lease_until = now_utc() - timedelta(seconds=1)
    monkeypatch.setattr(storage, "abort_multipart", original_abort)
    assert cleanup_one(postgres_database.sessions, storage)
    assert not storage.multipart
    assert not cleanup_one(postgres_database.sessions, storage)


def test_late_initialize_invalidates_cleanup_still_in_flight(
    login_client, postgres_database, storage, monkeypatch
):
    client, other = login_client(), login_client()
    init_entered, init_release, abort_entered, abort_release = Event(), Event(), Event(), Event()
    original_start, original_abort = storage.start_multipart, storage.abort_multipart

    def delayed_start(*args):
        init_entered.set()
        assert init_release.wait(10)
        return original_start(*args)

    def delayed_abort(*args):
        original_abort(*args)
        abort_entered.set()
        assert abort_release.wait(10)

    monkeypatch.setattr(storage, "start_multipart", delayed_start)
    monkeypatch.setattr(storage, "abort_multipart", delayed_abort)
    payload = {
        "filename": "late.png",
        "bytes": 3,
        "content_type": "image/png",
        "client_request_id": str(uuid4()),
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        initializing = pool.submit(client.post, "/api/uploads/resumable", json=payload)
        try:
            assert init_entered.wait(10)
            with postgres_database.sessions.begin() as session:
                upload = session.scalar(select(ResumableUpload))
                identifier = upload.upload_id
                upload.lease_until = now_utc() - timedelta(seconds=1)
            cancelling = pool.submit(other.delete, f"/api/uploads/{identifier}/resumable")
            assert abort_entered.wait(10)
            init_release.set()
            assert initializing.result(timeout=10).status_code == 409
        finally:
            init_release.set()
            abort_release.set()
        assert cancelling.result(timeout=10).status_code == 204
    with postgres_database.sessions() as session:
        upload = session.get(ResumableUpload, identifier)
        assert upload.cleaned_at is None and upload.lease_until is None
    assert len(storage.multipart) == 1
    monkeypatch.setattr(storage, "abort_multipart", original_abort)
    assert cleanup_one(postgres_database.sessions, storage)
    assert not storage.multipart
