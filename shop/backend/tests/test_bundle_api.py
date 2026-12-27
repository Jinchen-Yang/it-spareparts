"""打包 API 只创建不可变快照与任务；测试不访问 OSS、不运行压缩 worker。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.main import create_app
from app.models import PN, AgentJob, BundleRequest, Image
from app.services.storage import MemoryStorage

pytestmark = pytest.mark.postgres
LIMITS = {
    "max_images": 1000,
    "max_bytes": 1024 * 1024 * 1024,
    "part_max_images": 100,
    "part_max_bytes": 128 * 1024 * 1024,
}


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def test_app(postgres_settings, postgres_database, users, storage):
    settings = postgres_settings.model_copy(update={"watermark_text": ""})
    return create_app(settings, database=postgres_database, storage=storage)


def make_pn(client, database, specs=None, name="BUNDLE-PN"):
    created = client.post("/api/pn", json={"pn_display": name})
    assert created.status_code == 201, created.text
    pn = created.json()
    specs = [{"bytes": 100}] if specs is None else specs
    with database.sessions() as session:
        images = []
        for index, properties in enumerate(specs):
            values = {
                "file_no": index + 1,
                "filename": f"{name}_{index + 1}.png",
                "pn_id": UUID(pn["id"]),
                "oss_key": f"img/{pn['id']}/source-{index}.png",
                "sha256": hashlib.sha256(f"{pn['id']}:{index}".encode()).hexdigest(),
                "width": 10,
                "height": 10,
                "bytes": 100,
                "content_type": "image/png",
                "source": "phone",
                "status": "gallery",
                "sort_order": index,
                "is_defect": False,
                "uploaded_by": UUID(pn["created_by"]),
                **properties,
            }
            image = Image(**values)
            session.add(image)
            images.append(image)
        stored = session.get(PN, UUID(pn["id"]))
        stored.gallery_revision = len(specs)
        stored.has_image = any(image.status == "gallery" for image in images)
        session.commit()
    pn["gallery_revision"] = len(specs)
    return pn, images


def request_bundle(client, pn, **changes):
    return client.post(
        f"/api/pn/{pn['id']}/bundle",
        json={
            "grade": "good",
            "expected_revision": pn["gallery_revision"],
            "watermark": False,
            **changes,
        },
    )


def get_bundle(client, bundle_id):
    return client.get(f"/api/bundles/{bundle_id}")


def mark_done(database, bundle_id, *, expires_in=3600):
    expiry = datetime.now(UTC) + timedelta(seconds=expires_in)
    with database.sessions() as session:
        bundle = session.get(BundleRequest, UUID(bundle_id))
        session.get(AgentJob, bundle.job_id).status = "done"
        bundle.expires_at = expiry
        bundle.archives = [
            {
                "part": 1,
                "oss_key": f"bundle/{bundle.job_id}/part-001.zip",
                "filename": "备件-图片-001.zip",
                "image_count": bundle.image_count,
                "bytes": 256,
            }
        ]
        session.commit()
    return expiry


def test_preflight_counts_good_bad_and_excludes_candidate_deleted(login_client, postgres_database):
    client = login_client("staff")
    pn, _ = make_pn(
        client,
        postgres_database,
        [
            {"bytes": 100},
            {"bytes": 200, "is_defect": True},
            {"bytes": 300, "status": "candidate"},
            {"bytes": 400, "status": "deleted"},
            {"bytes": 500},
        ],
    )
    for query, count, total in [(None, 2, 600), ("good", 2, 600), ("bad", 3, 800)]:
        response = client.get(
            f"/api/pn/{pn['id']}/bundle", params={} if query is None else {"grade": query}
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "pn_id": pn["id"],
            "grade": query or "good",
            "gallery_revision": 5,
            "image_count": count,
            "total_bytes": total,
            "watermark_available": False,
            "limits": LIMITS,
        }
    assert client.get(f"/api/pn/{pn['id']}/bundle", params={"grade": "other"}).status_code == 422
    assert client.get(f"/api/pn/{uuid4()}/bundle").status_code == 404


def test_creation_and_preflight_do_not_read_or_write_objects_and_only_queue_bundle(
    login_client, postgres_database, storage, monkeypatch
):
    client = login_client()
    pn, _ = make_pn(client, postgres_database)

    def remote_access(*args, **kwargs):
        raise AssertionError("预检和排队不得访问远程对象")

    for method in ("read_limited", "put_if_absent", "signed_get"):
        monkeypatch.setattr(storage, method, remote_access)
    assert client.get(f"/api/pn/{pn['id']}/bundle").status_code == 200
    response = request_bundle(client, pn)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["pn_id"] == pn["id"]
    assert body["grade"] == "good"
    assert body["watermark"] is False
    assert body["status"] == "queued"
    assert body["image_count"] == 1
    assert body["total_bytes"] == 100
    assert body["archives"] == []
    assert body["error"] is None
    assert body["expires_at"] is None
    with postgres_database.sessions() as session:
        jobs = session.scalars(select(AgentJob).where(AgentJob.kind == "bundle")).all()
        assert len(jobs) == 1
        assert jobs[0].kind == "bundle"
        assert jobs[0].image_id is None
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 1
    assert get_bundle(client, body["id"]).json() == body


def test_snapshot_uses_gallery_order_and_survives_later_changes(login_client, postgres_database):
    client = login_client()
    pn, images = make_pn(
        client,
        postgres_database,
        [
            {"bytes": 300, "sort_order": 2},
            {"bytes": 100, "sort_order": 0},
            {"bytes": 200, "sort_order": 1, "is_defect": True},
        ],
    )
    response = request_bundle(
        client, pn, grade="bad", image_ids=[str(images[0].id), str(images[1].id)]
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["image_count"] == 2
    assert body["total_bytes"] == 400
    with postgres_database.sessions() as session:
        saved = session.get(BundleRequest, UUID(body["id"]))
        assert saved.pn_display == "BUNDLE-PN"
        snapshot = saved.images
        assert [item["image_id"] for item in snapshot] == [str(images[1].id), str(images[0].id)]
        assert [item["position"] for item in snapshot] == [1, 2]
        assert [item["bytes"] for item in snapshot] == [100, 300]
        assert [item["oss_key"] for item in snapshot] == [images[1].oss_key, images[0].oss_key]
        assert [item["sha256"] for item in snapshot] == [images[1].sha256, images[0].sha256]
        assert all(item["content_type"] == "image/png" and item["filename"] for item in snapshot)
        session.get(Image, images[1].id).status = "deleted"
        session.get(Image, images[0].id).bytes = 999
        session.get(PN, UUID(pn["id"])).gallery_revision += 1
        session.commit()
    assert get_bundle(client, body["id"]).json() == body
    with postgres_database.sessions() as session:
        assert session.get(BundleRequest, UUID(body["id"])).images == snapshot


@pytest.mark.parametrize(
    "selection", ["defect", "candidate", "deleted", "foreign", "duplicate", "empty"]
)
def test_selected_images_must_belong_to_current_grade_gallery(
    login_client, postgres_database, selection
):
    client = login_client()
    pn, images = make_pn(
        client,
        postgres_database,
        [{}, {"is_defect": True}, {"status": "candidate"}, {"status": "deleted"}],
    )
    if selection == "foreign":
        _, other_images = make_pn(client, postgres_database, name="OTHER-PN")
        ids = [str(other_images[0].id)]
    else:
        ids = {
            "defect": [str(images[1].id)],
            "candidate": [str(images[2].id)],
            "deleted": [str(images[3].id)],
            "duplicate": [str(images[0].id)] * 2,
            "empty": [],
        }[selection]
    assert request_bundle(client, pn, image_ids=ids).status_code == 422
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 0
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "bundle")
            )
            == 0
        )


def test_empty_gallery_stale_revision_and_invalid_extra_fields_are_rejected(
    login_client, postgres_database
):
    client = login_client()
    empty, _ = make_pn(client, postgres_database, [], name="EMPTY")
    assert client.get(f"/api/pn/{empty['id']}/bundle").json()["image_count"] == 0
    assert request_bundle(client, empty).status_code == 422
    pn, _ = make_pn(client, postgres_database)
    assert request_bundle(client, pn, expected_revision=0).status_code == 409
    assert request_bundle(client, pn, oss_key="forged.zip").status_code == 422
    assert request_bundle(client, pn, image_ids=[str(uuid4())] * 1001).status_code == 422


@pytest.mark.parametrize("kind", ["images", "bytes"])
def test_preflight_exposes_oversize_totals_and_creation_returns_limits(
    login_client, postgres_database, kind
):
    client = login_client()
    specs = [{}] * 1001 if kind == "images" else [{"bytes": 16 * 1024 * 1024}] * 65
    pn, _ = make_pn(client, postgres_database, specs)
    preflight = client.get(f"/api/pn/{pn['id']}/bundle")
    assert preflight.status_code == 200
    response = request_bundle(client, pn)
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["limits"] == LIMITS
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 0


@pytest.mark.parametrize("kind", ["images", "bytes"])
def test_exact_image_and_byte_limits_are_accepted(login_client, postgres_database, kind):
    client = login_client()
    specs = [{}] * 1000 if kind == "images" else [{"bytes": 16 * 1024 * 1024}] * 64
    pn, _ = make_pn(client, postgres_database, specs)
    response = request_bundle(client, pn)
    assert response.status_code == 202, response.text
    field = "image_count" if kind == "images" else "total_bytes"
    assert response.json()[field] == LIMITS["max_images" if kind == "images" else "max_bytes"]


def test_bundle_routes_require_authentication_csrf_and_ownership(
    client, login_client, postgres_database
):
    owner, other = login_client(), login_client("staff")
    pn, _ = make_pn(owner, postgres_database)
    assert client.get(f"/api/pn/{pn['id']}/bundle").status_code == 401
    assert request_bundle(client, pn).status_code == 401
    response = request_bundle(owner, pn)
    assert response.status_code == 202
    bundle_id = response.json()["id"]
    assert get_bundle(client, bundle_id).status_code == 401
    assert get_bundle(other, bundle_id).status_code == 403
    owner.headers.pop("X-CSRF-Token")
    assert request_bundle(owner, pn).status_code == 403
    assert get_bundle(owner, str(uuid4())).status_code == 404


def test_unavailable_watermark_is_reported_without_creating_a_job(login_client, postgres_database):
    client = login_client()
    pn, _ = make_pn(client, postgres_database)
    assert client.get(f"/api/pn/{pn['id']}/bundle").json()["watermark_available"] is False
    assert request_bundle(client, pn, watermark=True).status_code == 503
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "bundle")
            )
            == 0
        )


def test_active_request_is_reused_despite_selection_input_order_and_at_user_limit(
    login_client, postgres_database
):
    client = login_client()
    first, images = make_pn(client, postgres_database, [{}, {}])
    second, _ = make_pn(client, postgres_database, name="SECOND")
    third, _ = make_pn(client, postgres_database, name="THIRD")
    original = request_bundle(client, first, image_ids=[str(image.id) for image in images])
    assert original.status_code == 202
    assert request_bundle(client, second).status_code == 202
    repeated = request_bundle(
        client, first, image_ids=[str(image.id) for image in reversed(images)]
    )
    assert repeated.status_code == 202
    assert repeated.json()["id"] == original.json()["id"]
    denied = request_bundle(client, third)
    assert denied.status_code == 429
    assert denied.headers["retry-after"] == "5"
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 2


def test_idempotency_is_scoped_to_owner_and_gallery_revision(login_client, postgres_database):
    first, second = login_client(), login_client("staff")
    pn, _ = make_pn(first, postgres_database)
    one = request_bundle(first, pn).json()
    two = request_bundle(second, pn).json()
    assert one["id"] != two["id"]
    with postgres_database.sessions() as session:
        session.get(PN, UUID(pn["id"])).gallery_revision += 1
        session.commit()
    three = request_bundle(first, pn, expected_revision=pn["gallery_revision"] + 1)
    assert three.status_code == 202
    assert three.json()["id"] != one["id"]


def test_done_links_are_owner_scoped_short_lived_and_signed_outside_transaction(
    login_client,
    postgres_database,
    storage,
    monkeypatch,
):
    client = login_client()
    pn, _ = make_pn(client, postgres_database, name="中文型号")
    created = request_bundle(client, pn).json()
    expiry = mark_done(postgres_database, created["id"], expires_in=120)
    original = storage.signed_get
    calls = []

    def signed(key, expires_in=3600, **kwargs):
        assert postgres_database.engine.pool.checkedout() == 0
        calls.append((key, expires_in, kwargs))
        return original(key, expires_in, **kwargs)

    monkeypatch.setattr(storage, "signed_get", signed)
    response = get_bundle(client, created["id"])
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "done" and len(body["archives"]) == 1
    assert calls[0][1] <= 120
    assert calls[0][2]["download_filename"] == "备件-图片-001.zip"
    assert (
        datetime.fromisoformat(body["archives"][0]["expires_at"].replace("Z", "+00:00")) <= expiry
    )
    with postgres_database.sessions.begin() as session:
        session.get(BundleRequest, UUID(created["id"])).expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
    assert get_bundle(client, created["id"]).status_code == 410
    assert request_bundle(client, pn).json()["id"] != created["id"]


def test_concurrent_identical_creation_returns_one_job(login_client, postgres_database):
    first, second = login_client(), login_client()
    pn, _ = make_pn(first, postgres_database)
    barrier = Barrier(2)

    def create(client):
        barrier.wait(timeout=3)
        return request_bundle(client, pn)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(create, [first, second]))
    assert [response.status_code for response in responses] == [202, 202]
    assert len({response.json()["id"] for response in responses}) == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "bundle")
            )
            == 1
        )


def test_lost_response_can_be_replayed_after_gallery_changes(login_client, postgres_database):
    client = login_client()
    pn, images = make_pn(client, postgres_database)
    original = request_bundle(client, pn)
    with postgres_database.sessions.begin() as session:
        session.get(PN, UUID(pn["id"])).gallery_revision += 1
        session.get(Image, images[0].id).status = "deleted"
    replay = request_bundle(client, pn)
    assert replay.status_code == 202
    assert replay.json()["id"] == original.json()["id"]


def test_global_backpressure_applies_across_users(login_client, postgres_database, users):
    client = login_client()
    pn, _ = make_pn(client, postgres_database)
    with postgres_database.sessions.begin() as session:
        session.add_all(AgentJob(kind="bundle", pn_id=UUID(pn["id"])) for _ in range(100))
    response = request_bundle(client, pn)
    assert response.status_code == 429 and response.headers["retry-after"] == "5"
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(BundleRequest)) == 0


def test_watermark_text_is_snapshotted_and_changes_create_a_new_request(
    login_client,
    postgres_database,
    test_app,
):
    client = login_client()
    pn, _ = make_pn(client, postgres_database)
    test_app.state.settings.watermark_text = " 原水印 "
    assert client.get(f"/api/pn/{pn['id']}/bundle").json()["watermark_available"] is True
    first = request_bundle(client, pn, watermark=True).json()
    test_app.state.settings.watermark_text = "新水印"
    second = request_bundle(client, pn, watermark=True).json()
    assert first["id"] != second["id"]
    with postgres_database.sessions() as session:
        assert session.get(BundleRequest, UUID(first["id"])).watermark_text == "原水印"
        assert session.get(BundleRequest, UUID(second["id"])).watermark_text == "新水印"


def test_internal_job_failure_text_never_reaches_response(login_client, postgres_database):
    client = login_client()
    pn, _ = make_pn(client, postgres_database)
    created = request_bundle(client, pn).json()
    with postgres_database.sessions.begin() as session:
        bundle = session.get(BundleRequest, UUID(created["id"]))
        job = session.get(AgentJob, bundle.job_id)
        job.status = "failed"
        job.error = "https://secret.invalid/?AK=never-expose"
    response = get_bundle(client, created["id"])
    assert response.status_code == 200
    assert "never-expose" not in response.text
    assert response.json()["error"] == "打包失败，请稍后重试或联系管理员"


def test_api_to_cloud_zip_preserves_original_bytes_and_stable_pn_filenames(
    login_client,
    postgres_database,
    test_app,
    storage,
):
    from io import BytesIO
    from zipfile import ZipFile

    from test_image_api import picture, product, register, stage

    from app.services.cloud_images import FakeCloudImages
    from app.worker import run_once

    client = login_client()
    cloud = FakeCloudImages(storage)
    test_app.state.cloud_images = cloud
    pn = product(client, "中文PN")
    originals = {}
    for color in ("red", "blue"):
        data = picture(color)
        result = register(client, stage(client, storage, data), pn["id"])
        assert result.status_code == 201
        originals[result.json()["image"]["filename"]] = data
    pn["gallery_revision"] = 2

    class MetadataOnly:
        def __getattr__(self, name):
            if name in {"read_limited", "put_if_absent", "copy_if_absent"}:
                raise AssertionError("应用服务器不能读取图片或打包字节")
            return getattr(storage, name)

    test_app.state.storage = control = MetadataOnly()
    result = request_bundle(client, pn)
    assert result.status_code == 202
    bundle_id = result.json()["id"]
    for _ in range(5):
        if not run_once(postgres_database.sessions, control, cloud):
            break
    downloaded = get_bundle(client, bundle_id)
    assert downloaded.status_code == 200
    assert downloaded.json()["status"] == "done"
    assert downloaded.json()["archives"][0]["filename"] == "中文PN_1.zip"
    with postgres_database.sessions() as session:
        key = session.get(BundleRequest, UUID(bundle_id)).archives[0]["oss_key"]
    with ZipFile(BytesIO(storage.objects[key])) as archive:
        assert archive.namelist() == list(originals)
        assert {name: archive.read(name) for name in archive.namelist()} == originals
