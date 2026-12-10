"""itsp 图库集成接口：真实 PostgreSQL + 内存 OSS，不访问任何云服务。"""

import hashlib
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from PIL import Image as PillowImage
from pydantic import SecretStr
from sqlalchemy import func, inspect, select

from app.config import Settings
from app.main import create_app
from app.models import (
    PN,
    AgentJob,
    AuditLog,
    CatalogPartLink,
    Image,
    IntegrationRequestLog,
    UploadSession,
    now_utc,
)
from app.services.cloud_images import FakeCloudImages
from app.services.resumable import PART_SIZE
from app.services.storage import MemoryStorage

pytestmark = pytest.mark.postgres

BASE = "/api/integrations/gallery"
TOKEN = "itsp-gallery-test-token"
TOKEN_HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
ACTOR = "张三"
ACTOR_ENCODED = quote(ACTOR)
ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage):
    settings = Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        gallery_integration_token_sha256=TOKEN_HASH,
    )
    return create_app(
        settings,
        database=postgres_database,
        storage=storage,
        cloud_images=FakeCloudImages(storage),
    )


def headers(
    *,
    token=TOKEN,
    system="itsp",
    user=ACTOR_ENCODED,
    request_id=None,
    include_system=True,
    include_user=True,
):
    values = {"Authorization": f"Bearer {token}"}
    if include_system:
        values["X-Actor-System"] = system
    if include_user:
        values["X-Actor-User"] = user
    if request_id is not None:
        values["X-Request-Id"] = str(request_id)
    return values


def make_part(
    postgres_database,
    users,
    part_id,
    *,
    name=None,
    link_status="active",
    catalog_active=True,
    merged_into=None,
    with_link=True,
):
    name = name or f"ITSP-{part_id}"
    with postgres_database.sessions() as session:
        pn = PN(
            pn_norm=name,
            pn_display=name,
            created_by=users["admin"].id,
            catalog_active=catalog_active,
            merged_into_id=merged_into,
        )
        session.add(pn)
        session.flush()
        if with_link:
            session.add(
                CatalogPartLink(
                    source_namespace="itsp",
                    part_id=part_id,
                    pn_id=pn.id,
                    pn_std=name,
                    status=link_status,
                    upstream_updated_at=now_utc(),
                    last_seen_at=now_utc(),
                )
            )
        session.commit()
        return part_id, str(pn.id), pn.id


def picture(color="red", image_format="PNG"):
    with PillowImage.new("RGB", (64, 48), color) as image:
        output = BytesIO()
        image.save(output, format=image_format)
        return output.getvalue()


def signed_upload(client, storage, part_id, data, request_id, *, content_type="image/png"):
    response = client.post(
        f"{BASE}/parts/{part_id}/uploads/sign",
        json={"filename": "itsp.png", "bytes": len(data), "content_type": content_type},
        headers=headers(request_id=request_id),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    storage.accept_upload(body["fields"], data, content_type)
    return body


def register(client, part_id, upload_id, request_id, **fields):
    return client.post(
        f"{BASE}/parts/{part_id}/images",
        json={"upload_id": upload_id, "source": "upload", **fields},
        headers=headers(request_id=request_id),
    )


def upload_image(client, storage, part_id, color="red", **fields):
    signed = signed_upload(client, storage, part_id, picture(color), uuid4())
    response = register(client, part_id, signed["upload_id"], uuid4(), **fields)
    assert response.status_code == 201, response.text
    return response.json()


def list_images(client, part_id, request_id=None):
    return client.get(
        f"{BASE}/parts/{part_id}/images", headers=headers(request_id=request_id)
    )


def test_unconfigured_or_malformed_secret_returns_503(client, test_app, monkeypatch):
    for value in ("", "not-a-sha256", "A" * 63):
        monkeypatch.setattr(
            test_app.state.settings,
            "gallery_integration_token_sha256",
            SecretStr(value),
        )
        response = client.get(f"{BASE}/parts/1/images", headers=headers())
        assert response.status_code == 503, response.text


def test_authentication_and_actor_headers(client, postgres_database, users):
    part_id, _, _ = make_part(postgres_database, users, 9001)
    assert (
        client.get(f"{BASE}/parts/{part_id}/images", headers=headers(token="wrong")).status_code
        == 401
    )
    assert (
        client.get(
            f"{BASE}/parts/{part_id}/images", headers=headers(include_system=False)
        ).status_code
        == 400
    )
    assert (
        client.get(
            f"{BASE}/parts/{part_id}/images", headers=headers(include_user=False)
        ).status_code
        == 400
    )
    assert (
        client.get(f"{BASE}/parts/{part_id}/images", headers=headers(system="shop")).status_code
        == 400
    )
    assert (
        client.get(
            f"{BASE}/parts/{part_id}/images", headers=headers(user=quote("x" * 65))
        ).status_code
        == 400
    )
    assert (
        client.get(
            f"{BASE}/parts/{part_id}/images", headers=headers(user=quote("   "))
        ).status_code
        == 400
    )
    # GET 不要求幂等键；写接口缺少或非法 X-Request-Id 均为 400。
    assert client.get(f"{BASE}/parts/{part_id}/images", headers=headers()).status_code == 200
    payload = {"filename": "x.png", "bytes": 3, "content_type": "image/png"}
    assert (
        client.post(
            f"{BASE}/parts/{part_id}/uploads/sign", json=payload, headers=headers()
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"{BASE}/parts/{part_id}/uploads/sign",
            json=payload,
            headers=headers(request_id="not-a-uuid"),
        ).status_code
        == 400
    )


def test_list_by_part_and_invalid_products(client, postgres_database, users):
    part_id, pn_id, _ = make_part(postgres_database, users, 1001)
    response = list_images(client, part_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["part_id"] == part_id
    assert body["pn_id"] == pn_id
    assert body["gallery_revision"] == 0
    assert body["has_image"] is False
    assert body["main_image"] is None
    assert body["images"] == []
    assert body["candidates"] == []
    assert list_images(client, 999999).status_code == 404
    assert list_images(client, -1).status_code == 404

    # 映射状态为 merged：即使 pn 仍存在也不可见。
    merged_link_part, _, _ = make_part(postgres_database, users, 1002, link_status="merged")
    assert list_images(client, merged_link_part).status_code == 404

    # 商品本身已合并到另一 PN。
    target_part, _, target_id = make_part(postgres_database, users, 1003, name="ITSP-TARGET")
    merged_part, _, _ = make_part(
        postgres_database, users, 1004, name="ITSP-MERGED", merged_into=target_id
    )
    assert list_images(client, merged_part).status_code == 404
    assert list_images(client, target_part).status_code == 200

    inactive_part, _, _ = make_part(
        postgres_database, users, 1005, name="ITSP-INACTIVE", catalog_active=False
    )
    assert list_images(client, inactive_part).status_code == 404


def test_sign_register_list_and_duplicate_content(client, storage, postgres_database, users):
    part_id, pn_id, _ = make_part(postgres_database, users, 2001)
    request_id = uuid4()
    data = picture("red")
    signed = signed_upload(client, storage, part_id, data, uuid4())
    response = register(client, part_id, signed["upload_id"], request_id)
    assert response.status_code == 201, response.text
    body = response.json()
    image = body["image"]
    assert body["duplicate"] is False
    assert body["restored"] is False
    assert body["gallery_revision"] == 1
    assert image["pn_id"] == pn_id
    assert image["status"] == "gallery"
    assert image["sort_order"] == 0
    assert image["url"]
    assert image["thumb_url"] is None
    assert response.headers["etag"] == '"1"'

    detail = list_images(client, part_id)
    assert detail.status_code == 200
    listed = detail.json()
    assert listed["gallery_revision"] == 1
    assert listed["has_image"] is True
    assert [item["id"] for item in listed["images"]] == [image["id"]]
    assert listed["main_image"]["id"] == image["id"]
    assert listed["candidates"] == []

    with postgres_database.sessions() as session:
        stored = session.get(Image, UUID(image["id"]))
        assert stored.uploaded_by is None
        assert stored.oss_key in storage.objects
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(image["id"]), AuditLog.action == "image_create"
            )
        )
        assert audit.actor_id is None
        assert audit.detail["actor"] == f"itsp:{ACTOR}"
        assert audit.detail["request_id"] == str(request_id)

    # 同内容再次上传：返回首次图片，不再写图片或缩略图任务。
    duplicate_request = uuid4()
    duplicate = signed_upload(client, storage, part_id, data, uuid4())
    replay = register(client, part_id, duplicate["upload_id"], duplicate_request)
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["restored"] is False
    assert replay.json()["image"]["id"] == image["id"]
    assert replay.json()["gallery_revision"] == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "thumbnail")
            )
            == 1
        )


def test_resumable_upload_endpoints_are_part_bound(
    client, storage, postgres_database, users
):
    part_id, pn_id, _ = make_part(postgres_database, users, 3001)
    other_part, _, _ = make_part(postgres_database, users, 3002, name="ITSP-OTHER")
    payload = {
        "filename": "synthetic.png",
        "bytes": PART_SIZE + 7,
        "content_type": "image/png",
        "client_request_id": str(uuid4()),
    }
    request_id = uuid4()
    initialized = client.post(
        f"{BASE}/parts/{part_id}/uploads/resumable",
        json=payload,
        headers=headers(request_id=request_id),
    )
    assert initialized.status_code == 200, initialized.text
    upload = initialized.json()
    assert upload["status"] == "uploading"
    assert upload["pn_id"] == pn_id
    # 同号重放不再创建新会话。
    assert (
        client.post(
            f"{BASE}/parts/{part_id}/uploads/resumable",
            json=payload,
            headers=headers(request_id=request_id),
        ).json()
        == upload
    )
    assert (
        client.get(
            f"{BASE}/parts/{other_part}/uploads/{upload['upload_id']}/resumable",
            headers=headers(),
        ).status_code
        == 404
    )
    for number, data in ((1, b"a" * PART_SIZE), (2, b"lastone")):
        signed = client.post(
            f"{BASE}/parts/{part_id}/uploads/{upload['upload_id']}/parts/{number}/sign",
            headers=headers(request_id=uuid4()),
        )
        assert signed.status_code == 200, signed.text
        params = parse_qs(urlsplit(signed.json()["url"]).query)
        storage.accept_part(params["token"][0], params["signature"][0], data)
    current = client.get(
        f"{BASE}/parts/{part_id}/uploads/{upload['upload_id']}/resumable",
        headers=headers(),
    )
    assert current.status_code == 200
    assert [part["part_number"] for part in current.json()["parts"]] == [1, 2]
    completed = client.post(
        f"{BASE}/parts/{part_id}/uploads/{upload['upload_id']}/complete",
        headers=headers(request_id=uuid4()),
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"


def test_upload_ticket_cannot_be_registered_to_another_part(
    client, storage, postgres_database, users
):
    first, _, _ = make_part(postgres_database, users, 4001)
    second, _, _ = make_part(postgres_database, users, 4002, name="ITSP-SECOND")
    signed = signed_upload(client, storage, first, picture(), uuid4())
    response = register(client, second, signed["upload_id"], uuid4())
    assert response.status_code == 409, response.text
    assert list_images(client, second).json()["images"] == []


def test_reorder_main_and_defect_with_revision_protection(
    client, storage, postgres_database, users
):
    part_id, _, _ = make_part(postgres_database, users, 5001)
    first = upload_image(client, storage, part_id, "red")["image"]
    second = upload_image(client, storage, part_id, "green")["image"]
    third = upload_image(client, storage, part_id, "blue")["image"]
    request_id = uuid4()
    moved = client.patch(
        f"{BASE}/images/{third['id']}",
        json={"baseline_gallery_revision": 3, "sort_order": 0},
        headers=headers(request_id=request_id),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["gallery_revision"] == 4
    assert moved.headers["etag"] == '"4"'
    detail = list_images(client, part_id).json()
    assert [item["id"] for item in detail["images"]] == [
        third["id"],
        first["id"],
        second["id"],
    ]
    assert [item["sort_order"] for item in detail["images"]] == [0, 1, 2]
    assert detail["main_image"]["id"] == third["id"]

    stale = client.patch(
        f"{BASE}/images/{first['id']}",
        json={"baseline_gallery_revision": 3, "sort_order": 0},
        headers=headers(request_id=uuid4()),
    )
    assert stale.status_code == 409
    assert stale.headers["etag"] == '"4"'

    marked = client.patch(
        f"{BASE}/images/{third['id']}",
        json={"baseline_gallery_revision": 4, "is_defect": True},
        headers=headers(request_id=uuid4()),
    )
    assert marked.status_code == 200, marked.text
    assert marked.json()["image"]["is_defect"] is True
    assert list_images(client, part_id).json()["main_image"]["id"] == first["id"]

    with postgres_database.sessions() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(third["id"]), AuditLog.action == "image_update"
            )
        )
        assert audit.actor_id is None
        assert audit.detail["actor"] == f"itsp:{ACTOR}"


def test_delete_is_soft_and_bound_to_active_link(
    client, storage, postgres_database, users
):
    part_id, _, _ = make_part(postgres_database, users, 6001)
    first = upload_image(client, storage, part_id, "red")["image"]
    second = upload_image(client, storage, part_id, "blue")["image"]

    # 无 active 映射的商品：即使图片行存在也不能被外部删除。
    unlinked_part, unlinked_pn_id, _ = make_part(
        postgres_database, users, 6002, name="ITSP-UNLINKED", with_link=False
    )
    with postgres_database.sessions() as session:
        unlinked_image = Image(
            pn_id=unlinked_pn_id,
            file_no=1,
            filename="unlinked.png",
            oss_key="img/unlinked.png",
            width=64,
            height=48,
            bytes=4,
            content_type="image/png",
            sha256="f" * 64,
            source="upload",
            status="gallery",
            sort_order=0,
            thumbnail_status="pending",
        )
        session.add(unlinked_image)
        session.commit()
        unlinked_image_id = str(unlinked_image.id)
    assert (
        client.delete(
            f"{BASE}/images/{unlinked_image_id}",
            params={"baseline_gallery_revision": 0},
            headers=headers(request_id=uuid4()),
        ).status_code
        == 404
    )

    missing_revision = client.delete(
        f"{BASE}/images/{first['id']}", headers=headers(request_id=uuid4())
    )
    assert missing_revision.status_code == 428
    stale = client.delete(
        f"{BASE}/images/{first['id']}",
        params={"baseline_gallery_revision": 1},
        headers=headers(request_id=uuid4()),
    )
    assert stale.status_code == 409
    deleted = client.delete(
        f"{BASE}/images/{first['id']}",
        params={"baseline_gallery_revision": 2},
        headers=headers(request_id=uuid4()),
    )
    assert deleted.status_code == 204, deleted.text
    assert deleted.headers["etag"] == '"3"'
    detail = list_images(client, part_id).json()
    assert [item["id"] for item in detail["images"]] == [second["id"]]
    assert detail["images"][0]["sort_order"] == 0
    with postgres_database.sessions() as session:
        stored = session.get(Image, UUID(first["id"]))
        assert stored.status == "deleted"
        assert stored.deleted_at is not None
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(first["id"]), AuditLog.action == "image_delete"
            )
        )
        assert audit.actor_id is None
        assert audit.detail["actor"] == f"itsp:{ACTOR}"

    # 映射随后变为 merged：剩余图片也不能再被外部修改或删除。
    with postgres_database.sessions() as session:
        link = session.scalar(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == "itsp",
                CatalogPartLink.part_id == 6001,
            )
        )
        link.status = "merged"
        session.commit()
    assert (
        client.delete(
            f"{BASE}/images/{second['id']}",
            params={"baseline_gallery_revision": 3},
            headers=headers(request_id=uuid4()),
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"{BASE}/images/{second['id']}",
            json={"baseline_gallery_revision": 3, "is_defect": True},
            headers=headers(request_id=uuid4()),
        ).status_code
        == 404
    )


def test_idempotent_replays_and_conflicting_request_id(
    client, storage, postgres_database, users
):
    part_id, _, _ = make_part(postgres_database, users, 7001)
    request_id = uuid4()
    signed = signed_upload(client, storage, part_id, picture("red"), uuid4())
    first = register(client, part_id, signed["upload_id"], request_id)
    second = register(client, part_id, signed["upload_id"], request_id)
    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["etag"] == first.headers["etag"]
    image_id = first.json()["image"]["id"]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Image)) == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(IntegrationRequestLog)
                .where(IntegrationRequestLog.request_id == request_id)
            )
            == 1
        )

    # 同号用于其他路径：拒绝，不返回其他请求的结果。
    conflict = client.patch(
        f"{BASE}/images/{image_id}",
        json={"baseline_gallery_revision": 1, "is_defect": True},
        headers=headers(request_id=request_id),
    )
    assert conflict.status_code == 409

    patch_request = uuid4()
    patch_body = {"baseline_gallery_revision": 1, "is_defect": True}
    patched = client.patch(
        f"{BASE}/images/{image_id}", json=patch_body, headers=headers(request_id=patch_request)
    )
    assert patched.status_code == 200, patched.text
    replayed_patch = client.patch(
        f"{BASE}/images/{image_id}", json=patch_body, headers=headers(request_id=patch_request)
    )
    assert replayed_patch.status_code == 200
    assert replayed_patch.json() == patched.json()
    assert list_images(client, part_id).json()["gallery_revision"] == 2

    delete_request = uuid4()
    deleted = client.delete(
        f"{BASE}/images/{image_id}",
        params={"baseline_gallery_revision": 2},
        headers=headers(request_id=delete_request),
    )
    assert deleted.status_code == 204
    replayed_delete = client.delete(
        f"{BASE}/images/{image_id}",
        params={"baseline_gallery_revision": 2},
        headers=headers(request_id=delete_request),
    )
    assert replayed_delete.status_code == 204
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.entity_id == UUID(image_id), AuditLog.action == "image_delete")
            )
            == 1
        )

    # 业务失败不写留档：删除已删图片返回 404，且没有为这次请求留下重放结果。
    failed_request = uuid4()
    failed = client.delete(
        f"{BASE}/images/{image_id}",
        params={"baseline_gallery_revision": 2},
        headers=headers(request_id=failed_request),
    )
    assert failed.status_code == 404
    with postgres_database.sessions() as session:
        assert session.get(IntegrationRequestLog, failed_request) is None


def test_sign_request_is_idempotent(client, postgres_database, users):
    part_id, _, _ = make_part(postgres_database, users, 8001)
    request_id = uuid4()
    payload = {"filename": "x.png", "bytes": 3, "content_type": "image/png"}
    first = client.post(
        f"{BASE}/parts/{part_id}/uploads/sign",
        json=payload,
        headers=headers(request_id=request_id),
    )
    second = client.post(
        f"{BASE}/parts/{part_id}/uploads/sign",
        json=payload,
        headers=headers(request_id=request_id),
    )
    assert first.status_code == second.status_code == 200
    assert second.json() == first.json()
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(UploadSession)) == 1


def test_migration_round_trip_keeps_business_tables(postgres_database):
    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        pn_columns = [column["name"] for column in inspect(connection).get_columns("pn")]
        link_columns = [
            column["name"] for column in inspect(connection).get_columns("catalog_part_link")
        ]
        assert "part_id" not in pn_columns
        command.downgrade(config, "0023_catalog_import")
        connection.commit()
        names = set(inspect(connection).get_table_names())
        assert "integration_request_log" not in names
        assert "catalog_part_link" in names
        command.upgrade(config, "head")
        connection.commit()
        names = set(inspect(connection).get_table_names())
        assert "integration_request_log" in names
        assert "catalog_part_link" in names
        assert [column["name"] for column in inspect(connection).get_columns("pn")] == pn_columns
        assert [
            column["name"] for column in inspect(connection).get_columns("catalog_part_link")
        ] == link_columns
        columns = {
            column["name"]
            for column in inspect(connection).get_columns("integration_request_log")
        }
        assert columns == {
            "request_id",
            "actor_system",
            "actor_user",
            "method",
            "path",
            "status_code",
            "response_json",
            "created_at",
        }


def test_pool_images_share_main_photo_and_preserve_partial_results(
    client, login_client, postgres_database, users, storage, monkeypatch
):
    from app.services.storage import StorageUnavailable

    active, _, pn_id = make_part(postgres_database, users, 7001)
    empty, _, _ = make_part(postgres_database, users, 7002)
    retired, _, _ = make_part(postgres_database, users, 7003, catalog_active=False)
    for color in ("red", "green", "blue", "yellow"):
        upload_image(client, storage, active, color)
    with postgres_database.sessions() as session:
        defect, candidate, main, alternate = session.scalars(
            select(Image).where(Image.pn_id == pn_id).order_by(Image.sort_order, Image.file_no)
        ).all()
        defect.is_defect = True
        candidate.status = "candidate"
        main.thumbnail_status = "ready"
        main.thumb_key = "test/thumb.png"
        main_id = main.id
        main_key = main.oss_key
        session.commit()

    ids = [str(active), str(empty), str(retired), "9999", str(active)]
    staff = login_client("staff")
    public_path = "/api/model-parts/images"
    internal_path = f"{BASE}/model-parts/images"
    params = {"partIds": ",".join(ids)}
    displayed = staff.post(public_path, json={"partIds": ids})
    internal = client.get(internal_path, params=params, headers=headers())
    assert displayed.status_code == internal.status_code == 200
    assert displayed.headers["cache-control"] == internal.headers["cache-control"] == "no-store"
    items = displayed.json()["items"]
    assert displayed.json() == internal.json()
    assert [item["partId"] for item in items] == ids
    assert (
        items[0]
        == items[-1]
        == {
            "partId": str(active),
            "thumbnailUrl": storage.signed_get("test/thumb.png"),
            "imageUrl": storage.signed_get(main_key),
        }
    )
    assert list_images(client, active).json()["main_image"]["id"] == str(main_id)
    assert all(item["imageUrl"] is None and item["thumbnailUrl"] is None for item in items[1:-1])
    import base64

    storage.put_if_absent("test/thumb.png", picture("blue"), "image/png")
    bytes_path = f"{BASE}/model-parts/thumbnails"
    thumb_response = client.get(bytes_path, params=params, headers=headers())
    assert thumb_response.status_code == 200
    pictures = thumb_response.json()["items"]
    assert [entry["partId"] for entry in pictures] == ids
    assert base64.b64decode(pictures[0]["jpeg"]).startswith(b"\xff\xd8")
    assert all(entry["jpeg"] is None for entry in pictures[1:-1])
    assert client.get(bytes_path, params=params).status_code == 401
    with postgres_database.sessions() as session:
        session.get(Image, main_id).thumbnail_status = "pending"
        session.commit()
    pending = client.get(internal_path, params=params, headers=headers()).json()["items"][0]
    assert pending == {**items[0], "thumbnailUrl": None}

    def unavailable(*args, **kwargs):
        raise StorageUnavailable("unavailable")

    monkeypatch.setattr(storage, "signed_get", unavailable)
    assert client.get(internal_path, params=params, headers=headers()).status_code == 503
    assert staff.post(public_path, json={"partIds": ids}).status_code == 503


def test_pool_image_reads_enforce_identity_and_batch_bounds(client, login_client):
    public_path = "/api/model-parts/images"
    internal_path = f"{BASE}/model-parts/images"
    assert client.post(public_path, json={"partIds": ["1"]}).status_code in (401, 403)
    assert client.get(internal_path, params={"partIds": "1"}).status_code == 401
    assert (
        client.get(
            internal_path, params={"partIds": "1"}, headers=headers(token="stock")
        ).status_code
        == 401
    )
    assert (
        client.get(
            internal_path, params={"partIds": "1"}, headers=headers(include_user=False)
        ).status_code
        == 400
    )
    staff = login_client("staff")
    for invalid in (["1"] * 101, ["01"], [str(2**63)], ["1,2"]):
        assert staff.post(public_path, json={"partIds": invalid}).status_code == 422
    for invalid_query in (",".join(["1"] * 101), "01", str(2**63), "1,x"):
        assert (
            client.get(
                internal_path, params={"partIds": invalid_query}, headers=headers()
            ).status_code
            == 422
        )
    assert staff.post(public_path, json={"partIds": []}).json() == {"items": []}
