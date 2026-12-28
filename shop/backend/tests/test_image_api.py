"""图片接口使用真实 PostgreSQL 和内存存储，不请求 OSS 或其他外网。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Barrier, Event, Lock
from uuid import UUID, uuid4

import pytest
from PIL import Image as PillowImage
from sqlalchemy import func, select

from app.main import create_app
from app.models import PN, AgentJob, AuditLog, Image, UploadSession
from app.services.cloud_images import FakeCloudImages
from app.services.storage import MemoryStorage

pytestmark = pytest.mark.postgres
MAX_BYTES = 20 * 1024 * 1024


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


def picture(color="red", image_format="PNG"):
    with PillowImage.new("RGB", (64, 48), color) as image:
        output = BytesIO()
        image.save(output, format=image_format)
        return output.getvalue()


def product(client, name="IMAGE-PN"):
    response = client.post("/api/pn", json={"pn_display": name})
    assert response.status_code == 201, response.text
    return response.json()


def ticket(client, data, content_type="image/png", filename="贴码.png"):
    response = client.post(
        "/api/uploads/sign",
        json={"filename": filename, "bytes": len(data), "content_type": content_type},
    )
    assert response.status_code == 200, response.text
    return response.json()


def stage(client, storage, data, content_type="image/png"):
    signed = ticket(client, data, content_type)
    storage.accept_upload(signed["fields"], data, content_type)
    return signed


def register(client, upload, pn_id, **fields):
    return client.post(
        "/api/images",
        json={"upload_id": upload["upload_id"], "pn_id": pn_id, "source": "upload", **fields},
    )


def upload(client, storage, pn_id, color="red", **fields):
    signed = stage(client, storage, picture(color))
    response = register(client, signed, pn_id, **fields)
    assert response.status_code == 201, response.text
    return response.json()


def gallery(client, pn_id):
    response = client.get(f"/api/pn/{pn_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_upload_tickets_are_user_bound_random_and_limited(login_client, postgres_database):
    client = login_client("staff")
    before = datetime.now(UTC)
    first = ticket(client, picture(), filename="../../原图.png")
    second = ticket(client, picture(), filename="../../原图.png")
    assert first["method"] == "POST"
    assert first["url"]
    assert isinstance(first["headers"], dict)
    assert first["max_bytes"] == MAX_BYTES
    assert first["fields"]["key"].startswith("uploads/")
    assert "原图" not in first["fields"]["key"]
    assert ".." not in first["fields"]["key"]
    assert first["fields"]["key"] != second["fields"]["key"]
    assert first["upload_id"] != second["upload_id"]
    expires = datetime.fromisoformat(first["expires_at"].replace("Z", "+00:00"))
    assert timedelta(minutes=9) < expires - before <= timedelta(minutes=10, seconds=5)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(UploadSession)) == 2
        assert session.scalar(select(func.count()).select_from(Image)) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"bytes": 0},
        {"bytes": MAX_BYTES + 1},
        {"content_type": "image/gif"},
        {"content_type": "image/svg+xml"},
        {"filename": ""},
        {"sha256": "a" * 64},
        {"key": "gallery/forged.png"},
    ],
)
def test_invalid_upload_signature_requests_are_rejected(login_client, changes):
    payload = {"filename": "photo.png", "bytes": 200, "content_type": "image/png", **changes}
    assert login_client().post("/api/uploads/sign", json=payload).status_code == 422


def test_upload_and_gallery_mutations_require_login_and_csrf(client, login_client, storage):
    assert (
        client.post(
            "/api/uploads/sign",
            json={"filename": "x.png", "bytes": 100, "content_type": "image/png"},
        ).status_code
        == 401
    )
    authenticated = login_client()
    pn = product(authenticated)
    image = upload(authenticated, storage, pn["id"])["image"]
    unsigned_registration = stage(authenticated, storage, picture("blue"))
    authenticated.headers.pop("X-CSRF-Token")
    assert register(authenticated, unsigned_registration, pn["id"]).status_code == 403
    assert (
        authenticated.post(
            "/api/uploads/sign",
            json={"filename": "x.png", "bytes": 100, "content_type": "image/png"},
        ).status_code
        == 403
    )
    assert (
        authenticated.patch(
            f"/api/images/{image['id']}", json={"expected_revision": 1, "is_defect": True}
        ).status_code
        == 403
    )
    assert (
        authenticated.delete(f"/api/images/{image['id']}", headers={"If-Match": '"1"'}).status_code
        == 403
    )


@pytest.mark.parametrize(
    ("image_format", "content_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")],
)
def test_register_uses_actual_content_and_enqueues_thumbnail(
    login_client, storage, postgres_database, image_format, content_type
):
    client = login_client("staff")
    pn = product(client)
    data = picture(image_format=image_format)
    signed = stage(client, storage, data, content_type)
    response = register(client, signed, pn["id"], source="phone")
    assert response.status_code == 201, response.text
    registered = response.json()
    image = registered["image"]
    assert registered["duplicate"] is False
    assert registered["restored"] is False
    assert registered["gallery_revision"] == 1
    assert image["pn_id"] == pn["id"]
    assert (image["width"], image["height"], image["bytes"]) == (64, 48, len(data))
    assert image["content_type"] == content_type
    assert image["status"] == "gallery"
    assert image["source"] == "phone"
    assert image["sort_order"] == 0
    assert image["is_defect"] is False
    assert image["thumbnail_status"] == "pending"
    assert image["thumb_url"] is None
    assert image["url"]
    with postgres_database.sessions() as session:
        stored = session.get(Image, UUID(image["id"]))
        assert stored.sha256 == hashlib.sha256(data).hexdigest()
        assert not stored.oss_key.startswith("uploads/")
        assert storage.objects[stored.oss_key] == data
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )
    detail = gallery(client, pn["id"])
    assert detail["has_image"] is True
    assert detail["main_image"]["id"] == image["id"]
    assert [item["id"] for item in detail["images"]] == [image["id"]]
    assert detail["candidates"] == []
    listed = client.get("/api/pn", params={"stock": "all"}).json()["items"][0]
    assert listed["has_image"] is True
    assert listed["main_image"]["id"] == image["id"]
    assert listed["gallery_revision"] == 1


def test_duplicate_and_consumed_ticket_replay_preserve_original_metadata(
    login_client, storage, postgres_database
):
    client = login_client()
    pn = product(client)
    data = picture()
    signed = stage(client, storage, data)
    original = register(client, signed, pn["id"], source="phone").json()
    for duplicate_ticket in (signed, stage(client, storage, data)):
        response = register(client, duplicate_ticket, pn["id"], is_defect=True)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["duplicate"] is True
        assert body["restored"] is False
        assert body["image"] == original["image"]
        assert body["gallery_revision"] == original["gallery_revision"]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )


def test_same_bytes_may_belong_to_different_pn(login_client, storage, postgres_database):
    client = login_client()
    first, second = product(client, "FIRST"), product(client, "SECOND")
    one = upload(client, storage, first["id"])
    two = upload(client, storage, second["id"])
    assert one["image"]["id"] != two["image"]["id"]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 2


def test_consumed_ticket_cannot_be_reused_for_another_pn(login_client, storage):
    client = login_client()
    first, second = product(client, "FIRST"), product(client, "SECOND")
    signed = stage(client, storage, picture())
    assert register(client, signed, first["id"]).status_code == 201
    assert register(client, signed, second["id"]).status_code == 409
    assert gallery(client, second["id"])["images"] == []


def test_other_users_cannot_register_an_upload_ticket(login_client, storage):
    owner, other = login_client(), login_client("staff")
    pn = product(owner)
    signed = stage(owner, storage, picture())
    assert register(other, signed, pn["id"]).status_code == 403
    assert register(owner, signed, pn["id"]).status_code == 201


def test_expired_upload_ticket_is_rejected(login_client, storage, postgres_database):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())
    with postgres_database.sessions() as session:
        session.get(UploadSession, UUID(signed["upload_id"])).expires_at = datetime.now(
            UTC
        ) - timedelta(seconds=1)
        session.commit()
    assert register(client, signed, pn["id"]).status_code == 410
    assert gallery(client, pn["id"])["images"] == []


@pytest.mark.parametrize("case", ["missing", "bytes", "mime", "invalid"])
def test_registration_rejects_unverified_object_without_database_effects(
    login_client, storage, postgres_database, case
):
    client = login_client()
    pn = product(client)
    data = picture()
    signed = ticket(client, data)
    if case == "bytes":
        storage.put_if_absent(signed["fields"]["key"], data + b"x", "image/png")
    elif case == "mime":
        jpeg = picture(image_format="JPEG")
        signed = ticket(client, jpeg)
        storage.put_if_absent(signed["fields"]["key"], jpeg, "image/png")
    elif case == "invalid":
        garbage = b"this is not a real picture"
        signed = ticket(client, garbage)
        storage.put_if_absent(signed["fields"]["key"], garbage, "image/png")
    response = register(client, signed, pn["id"])
    assert response.status_code == (409 if case == "missing" else 422), response.text
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 0
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 0
        )
    detail = gallery(client, pn["id"])
    assert detail["has_image"] is False
    assert detail["gallery_revision"] == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"sha256": "a" * 64},
        {"oss_key": "forged/key"},
        {"status": "gallery"},
        {"sort_order": 0},
        {"source": "crawl"},
    ],
)
def test_registration_rejects_client_controlled_identity_or_status(login_client, storage, extra):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())
    assert register(client, signed, pn["id"], **extra).status_code == 422
    assert gallery(client, pn["id"])["images"] == []


def test_reordering_compacts_gallery_and_stale_revision_has_no_effect(login_client, storage):
    client = login_client()
    pn = product(client)
    images = [
        upload(client, storage, pn["id"], color)["image"] for color in ("red", "green", "blue")
    ]
    response = client.patch(
        f"/api/images/{images[2]['id']}", json={"expected_revision": 3, "sort_order": 0}
    )
    assert response.status_code == 200, response.text
    assert response.json()["gallery_revision"] == 4
    detail = gallery(client, pn["id"])
    assert [item["id"] for item in detail["images"]] == [
        images[2]["id"],
        images[0]["id"],
        images[1]["id"],
    ]
    assert [item["sort_order"] for item in detail["images"]] == [0, 1, 2]
    assert detail["main_image"]["id"] == images[2]["id"]
    assert (
        client.patch(
            f"/api/images/{images[0]['id']}", json={"expected_revision": 3, "sort_order": 0}
        ).status_code
        == 409
    )
    assert gallery(client, pn["id"]) == detail


def test_delete_requires_revision_soft_deletes_and_compacts(
    login_client, storage, postgres_database
):
    client = login_client()
    pn = product(client)
    first = upload(client, storage, pn["id"])["image"]
    second = upload(client, storage, pn["id"], "blue")["image"]
    path = f"/api/images/{first['id']}"
    assert client.delete(path).status_code == 428
    assert client.delete(path, headers={"If-Match": '"1"'}).status_code == 409
    deleted = client.delete(path, headers={"If-Match": '"2"'})
    assert deleted.status_code == 204, deleted.text
    assert deleted.headers["etag"] == '"3"'
    detail = gallery(client, pn["id"])
    assert [item["id"] for item in detail["images"]] == [second["id"]]
    assert detail["images"][0]["sort_order"] == 0
    assert detail["main_image"]["id"] == second["id"]
    with postgres_database.sessions() as session:
        stored = session.get(Image, UUID(first["id"]))
        assert stored.status == "deleted"
        assert stored.oss_key in storage.objects
    assert (
        client.delete(f"/api/images/{second['id']}", headers={"If-Match": '"3"'}).status_code == 204
    )
    detail = gallery(client, pn["id"])
    assert detail["has_image"] is False
    assert detail["main_image"] is None
    assert detail["images"] == []


def test_fresh_upload_restores_deleted_image_but_old_ticket_cannot(login_client, storage):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())
    original = register(client, signed, pn["id"]).json()["image"]
    second = upload(client, storage, pn["id"], "blue")["image"]
    assert (
        client.delete(f"/api/images/{original['id']}", headers={"If-Match": '"2"'}).status_code
        == 204
    )
    assert register(client, signed, pn["id"]).status_code == 409
    restored = register(client, stage(client, storage, picture()), pn["id"], is_defect=True)
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["restored"] is True
    assert body["image"]["id"] == original["id"]
    assert body["image"]["is_defect"] == original["is_defect"]
    assert body["image"]["source"] == original["source"]
    assert body["image"]["sort_order"] == 1
    assert body["gallery_revision"] == 4
    assert [item["id"] for item in gallery(client, pn["id"])["images"]] == [
        second["id"],
        original["id"],
    ]


def test_defect_images_count_as_images_but_never_as_main_image(login_client, storage):
    client = login_client()
    pn = product(client)
    defect = upload(client, storage, pn["id"], is_defect=True)["image"]
    detail = gallery(client, pn["id"])
    assert detail["has_image"] is True
    assert detail["main_image"] is None
    normal = upload(client, storage, pn["id"], "blue")["image"]
    assert gallery(client, pn["id"])["main_image"]["id"] == normal["id"]
    changed = client.patch(
        f"/api/images/{normal['id']}", json={"expected_revision": 2, "is_defect": True}
    )
    assert changed.status_code == 200
    assert gallery(client, pn["id"])["main_image"] is None
    changed = client.patch(
        f"/api/images/{defect['id']}", json={"expected_revision": 3, "is_defect": False}
    )
    assert changed.status_code == 200
    assert gallery(client, pn["id"])["main_image"]["id"] == defect["id"]


def test_candidate_does_not_count_until_promoted_to_gallery(
    login_client, storage, postgres_database
):
    client = login_client()
    pn = product(client)
    registered = upload(client, storage, pn["id"])["image"]
    with postgres_database.sessions() as session:
        session.get(Image, UUID(registered["id"])).status = "candidate"
        session.get(PN, UUID(pn["id"])).has_image = False
        session.commit()
    detail = gallery(client, pn["id"])
    assert detail["images"] == []
    assert detail["has_image"] is False
    assert detail["main_image"] is None
    assert [image["id"] for image in detail["candidates"]] == [registered["id"]]
    repeated = register(client, stage(client, storage, picture()), pn["id"])
    assert repeated.status_code == 200
    assert repeated.json()["duplicate"] is True
    assert repeated.json()["image"]["status"] == "candidate"
    assert repeated.json()["gallery_revision"] == 1
    assert gallery(client, pn["id"])["images"] == []
    second = upload(client, storage, pn["id"], "blue")["image"]
    promoted = client.patch(
        f"/api/images/{registered['id']}", json={"expected_revision": 2, "status": "gallery"}
    )
    assert promoted.status_code == 200, promoted.text
    detail = gallery(client, pn["id"])
    assert detail["candidates"] == []
    assert [image["id"] for image in detail["images"]] == [second["id"], registered["id"]]
    assert [image["sort_order"] for image in detail["images"]] == [0, 1]
    assert detail["has_image"] is True


def test_concurrent_gallery_edits_require_a_fresh_revision(login_client, storage):
    first, second = login_client(), login_client("staff")
    pn = product(first)
    image = upload(first, storage, pn["id"])["image"]
    barrier = Barrier(2)

    def edit(client):
        barrier.wait(timeout=10)
        return client.patch(
            f"/api/images/{image['id']}", json={"expected_revision": 1, "is_defect": True}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(edit, client) for client in (first, second)]
        assert sorted(future.result(timeout=15) for future in futures) == [200, 409]
    assert gallery(first, pn["id"])["gallery_revision"] == 2


def test_concurrent_duplicate_registration_adds_one_image_and_one_job(
    login_client, storage, postgres_database
):
    clients = [login_client(), login_client("staff")]
    pn = product(clients[0])
    tickets = [stage(client, storage, picture()) for client in clients]
    barrier = Barrier(2)

    def save(client, signed):
        barrier.wait(timeout=10)
        return register(client, signed, pn["id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save, client, signed) for client, signed in zip(clients, tickets)]
        results = [future.result(timeout=15) for future in futures]
    assert sorted(result.status_code for result in results) == [200, 201]
    assert len({result.json()["image"]["id"] for result in results}) == 1
    assert gallery(clients[0], pn["id"])["gallery_revision"] == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )


def test_gallery_has_no_nine_image_limit(login_client, storage):
    client = login_client()
    pn = product(client)
    for index in range(10):
        upload(client, storage, pn["id"], (index * 20, 10, 50))
    detail = gallery(client, pn["id"])
    assert len(detail["images"]) == 10
    assert [image["sort_order"] for image in detail["images"]] == list(range(10))
    assert detail["gallery_revision"] == 10


def test_unknown_pn_or_upload_ticket_is_not_registered(login_client, storage):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())
    stored_before = dict(storage.objects)
    assert register(client, signed, str(uuid4())).status_code == 404
    assert storage.objects == stored_before
    assert register(client, {"upload_id": str(uuid4())}, pn["id"]).status_code == 404
    assert gallery(client, pn["id"])["images"] == []


def test_registration_rejects_actual_oversize_even_if_declared_small(login_client, storage):
    client = login_client()
    pn = product(client)
    signed = ticket(client, picture())
    storage.put_if_absent(signed["fields"]["key"], b"x" * (MAX_BYTES + 1), "image/png")
    assert register(client, signed, pn["id"]).status_code == 413
    assert gallery(client, pn["id"])["images"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"is_defect": True},
        {"expected_revision": 1, "sort_order": -1},
        {"expected_revision": 1, "sort_order": 1},
        {"expected_revision": 1, "status": "deleted"},
        {"expected_revision": 1, "oss_key": "forged/key"},
        {"expected_revision": 2147483648, "is_defect": True},
    ],
)
def test_gallery_patch_requires_revision_and_only_allows_defined_changes(
    login_client, storage, payload
):
    client = login_client()
    pn = product(client)
    original = upload(client, storage, pn["id"])["image"]
    before = gallery(client, pn["id"])
    assert client.patch(f"/api/images/{original['id']}", json=payload).status_code == 422
    assert gallery(client, pn["id"]) == before


def test_registration_rolls_back_when_thumbnail_enqueue_fails(
    login_client, storage, postgres_database, monkeypatch
):
    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())

    def unavailable_queue(*args, **kwargs):
        raise RuntimeError("模拟缩略图任务入库失败")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.registration.enqueue_thumbnail", unavailable_queue)
        with pytest.raises(RuntimeError, match="模拟缩略图任务入库失败"):
            register(client, signed, pn["id"])
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert session.scalar(select(Image)).status == "processing"
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 0
        )

        assert session.scalar(select(func.count()).select_from(AuditLog)) == 0
        assert session.get(UploadSession, UUID(signed["upload_id"])).consumed_image_id is None
    detail = gallery(client, pn["id"])
    assert detail["gallery_revision"] == 0
    assert detail["has_image"] is False
    assert register(client, signed, pn["id"]).status_code == 201


def test_gallery_changes_leave_actor_audit_records(login_client, storage, postgres_database, users):
    client = login_client("staff")
    pn = product(client)
    image = upload(client, storage, pn["id"])["image"]
    assert (
        client.patch(
            f"/api/images/{image['id']}", json={"expected_revision": 1, "is_defect": True}
        ).status_code
        == 200
    )
    assert (
        client.delete(f"/api/images/{image['id']}", headers={"If-Match": '"2"'}).status_code == 204
    )
    with postgres_database.sessions() as session:
        records = session.scalars(
            select(AuditLog).where(AuditLog.entity_id == UUID(image["id"]))
        ).all()
        assert {record.action for record in records} == {
            "image_create",
            "image_update",
            "image_delete",
        }
        assert {record.actor_id for record in records} == {users["staff"].id}


@pytest.mark.parametrize("revision", ['"2147483648"', '"' + "9" * 5000 + '"'])
def test_delete_rejects_out_of_range_or_excessive_revision(login_client, storage, revision):
    client = login_client()
    pn = product(client)
    image = upload(client, storage, pn["id"])["image"]
    assert (
        client.delete(f"/api/images/{image['id']}", headers={"If-Match": revision}).status_code
        == 422
    )
    assert gallery(client, pn["id"])["gallery_revision"] == 1


def pause_first_storage_call(monkeypatch, storage, operation):
    """只暂停第一个远程操作，后续调用可正常完成，不通过 sleep 猜测调度。"""
    entered, release = Event(), Event()
    decision = Lock()
    original = getattr(storage, operation)

    def delayed(key, *args, **kwargs):
        with decision:
            first = not entered.is_set()
            if first:
                entered.set()
        if first and not release.wait(timeout=5):
            raise AssertionError("测试未及时释放模拟的存储请求")
        return original(key, *args, **kwargs)

    monkeypatch.setattr(storage, operation, delayed)
    return entered, release


@pytest.mark.parametrize("operation", ["read_limited", "copy_if_absent"])
def test_slow_registration_storage_does_not_block_existing_gallery_edits(
    login_client, storage, monkeypatch, operation
):
    uploader, editor = login_client(), login_client("staff")
    pn = product(uploader)
    existing = upload(uploader, storage, pn["id"])["image"]
    signed = stage(uploader, storage, picture("blue"))
    entered, release = pause_first_storage_call(monkeypatch, storage, operation)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_upload = pool.submit(register, uploader, signed, pn["id"])
        try:
            assert entered.wait(timeout=2), "注册请求未进入存储操作"
            pending_edit = pool.submit(
                editor.patch,
                f"/api/images/{existing['id']}",
                json={"expected_revision": 1, "is_defect": True},
            )
            edited = pending_edit.result(timeout=2)
            assert edited.status_code == 200, edited.text
            assert edited.json()["gallery_revision"] == 2
            assert not release.is_set()
        finally:
            release.set()
        registered = pending_upload.result(timeout=3)
    assert registered.status_code == 201, registered.text
    detail = gallery(editor, pn["id"])
    assert detail["gallery_revision"] == 3
    assert [item["sort_order"] for item in detail["images"]] == [0, 1]
    assert detail["images"][0]["id"] == existing["id"]
    assert detail["images"][0]["is_defect"] is True


@pytest.mark.parametrize(
    ("operation", "completed_state"),
    [
        ("read_limited", "active"),
        ("read_limited", "deleted"),
        ("read_limited", "other_pn"),
        ("copy_if_absent", "active"),
        ("copy_if_absent", "deleted"),
    ],
)
def test_slow_storage_does_not_lock_ticket_or_break_concurrent_replay(
    login_client, storage, postgres_database, monkeypatch, operation, completed_state
):
    first, second = login_client(), login_client()
    pn = product(first)
    target = product(first, "OTHER-PN") if completed_state == "other_pn" else pn
    signed = stage(first, storage, picture())
    entered, release = pause_first_storage_call(monkeypatch, storage, operation)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_first = pool.submit(register, first, signed, pn["id"])
        try:
            assert entered.wait(timeout=2), "注册请求未进入存储操作"
            pending_second = pool.submit(register, second, signed, target["id"])
            completed = pending_second.result(timeout=2)
            assert completed.status_code == 201, completed.text
            if completed_state == "deleted":
                deleted = second.delete(
                    f"/api/images/{completed.json()['image']['id']}",
                    headers={"If-Match": '"1"'},
                )
                assert deleted.status_code == 204, deleted.text
            assert not release.is_set()
        finally:
            release.set()
        replayed = pending_first.result(timeout=3)
    if completed_state == "active":
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()["duplicate"] is True
        assert replayed.json()["image"]["id"] == completed.json()["image"]["id"]
        assert replayed.json()["gallery_revision"] == 1
    else:
        assert replayed.status_code == 409, replayed.text
    detail = gallery(first, pn["id"])
    assert detail["gallery_revision"] == {"active": 1, "deleted": 2, "other_pn": 0}[completed_state]
    if completed_state != "active":
        assert detail["images"] == []
        assert detail["has_image"] is False
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )
        assert session.get(UploadSession, UUID(signed["upload_id"])).consumed_image_id == (
            UUID(completed.json()["image"]["id"])
        )


def test_direct_upload_ticket_binds_pn_and_number_does_not_follow_sorting(login_client, storage):
    client = login_client()
    pn = product(client, "PART/型号:1")
    other = product(client, "OTHER")
    data = picture()
    signed = client.post(
        "/api/uploads/sign",
        json={
            "pn_id": pn["id"],
            "filename": "原稿.png",
            "bytes": len(data),
            "content_type": "image/png",
        },
    ).json()
    storage.accept_upload(signed["fields"], data, "image/png")
    assert register(client, signed, other["id"]).status_code == 409
    first = register(client, signed, pn["id"]).json()["image"]
    second = upload(client, storage, pn["id"], "blue")["image"]
    assert first["filename"] == "PART_型号_1_1.png"
    assert (first["file_no"], second["file_no"]) == (1, 2)
    assert (
        client.patch(
            f"/api/images/{second['id']}",
            json={
                "expected_revision": 2,
                "sort_order": 0,
            },
        ).status_code
        == 200
    )
    assert [item["file_no"] for item in gallery(client, pn["id"])["images"]] == [2, 1]
    assert (
        client.delete(f"/api/images/{first['id']}", headers={"If-Match": '"3"'}).status_code == 204
    )
    third = upload(client, storage, pn["id"], "green")["image"]
    assert third["file_no"] == 3
    restored = register(client, stage(client, storage, picture()), pn["id"]).json()["image"]
    assert restored["file_no"] == 1 and restored["filename"] == first["filename"]


def test_concurrent_distinct_images_reserve_unique_pn_numbers(
    login_client, storage, postgres_database
):
    clients = [login_client(), login_client("staff")]
    pn = product(clients[0])
    tickets = [
        stage(client, storage, picture(color)) for client, color in zip(clients, ["red", "blue"])
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(register, client, signed, pn["id"])
            for client, signed in zip(clients, tickets)
        ]
        results = [future.result(timeout=10) for future in futures]
    assert [result.status_code for result in results] == [201, 201]
    assert {result.json()["image"]["file_no"] for result in results} == {1, 2}
    with postgres_database.sessions() as session:
        assert session.get(PN, UUID(pn["id"])).next_image_no == 3


def test_copy_succeeded_before_timeout_recovers_without_application_image_bytes(
    login_client,
    storage,
    test_app,
    postgres_database,
    monkeypatch,
):
    from app.models import UploadIntent
    from app.services.storage import StorageUnavailable
    from app.worker import run_once

    class MetadataOnlyStorage:
        def __getattr__(self, name):
            if name in {"read_limited", "put_if_absent", "copy_if_absent"}:
                raise AssertionError("应用服务器不得读写图片字节或自行复制图片")
            return getattr(storage, name)

    client = login_client()
    pn = product(client)
    signed = stage(client, storage, picture())
    test_app.state.storage = control = MetadataOnlyStorage()
    cloud = test_app.state.cloud_images
    original = cloud.copy

    def copied_then_timeout(*args, **kwargs):
        original(*args, **kwargs)
        raise StorageUnavailable("模拟云端成功后响应中断")

    with monkeypatch.context() as patch:
        patch.setattr(cloud, "copy", copied_then_timeout)
        assert register(client, signed, pn["id"]).status_code == 503
    with postgres_database.sessions.begin() as session:
        ticket_row = session.get(UploadSession, UUID(signed["upload_id"]))
        ticket_row.expires_at = datetime.now(UTC) - timedelta(hours=1)
        intent = session.get(UploadIntent, ticket_row.id)
        pending = session.get(Image, intent.image_id)
        assert pending.status == "processing" and pending.file_no == 1
        key = pending.oss_key
        assert key in storage.objects
    assert gallery(client, pn["id"])["images"] == []
    assert run_once(postgres_database.sessions, control, cloud)
    replay = register(client, signed, pn["id"])
    assert replay.status_code == 200, replay.text
    assert replay.json()["image"]["file_no"] == 1
    assert replay.json()["duplicate"] is True
    assert run_once(postgres_database.sessions, control, cloud)
    assert gallery(client, pn["id"])["images"][0]["thumbnail_status"] == "ready"
    assert len([item for item in storage.objects if item.startswith("img/")]) == 1
