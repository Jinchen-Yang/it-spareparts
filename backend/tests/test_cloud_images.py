"""云端图片链路离线验收：业务端只发 JSON，运行端完整解码、校验与复制。"""

import asyncio
import hashlib
import json
import threading
import time
import uuid
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.cloud_worker import LocalCloudImages, create_cloud_app
from app.config import Settings
from app.services.cloud_images import (
    FakeCloudImages,
    HTTPCloudImages,
    canonical_body,
    create_cloud_images,
    request_signature,
)
from app.services.image_processing import ImageValidationError
from app.services.storage import (
    MemoryStorage,
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    StorageNotConfigured,
    StorageUnavailable,
)

SECRET = "offline-cloud-image-secret-32-characters"
SOURCE = "uploads/user/ticket"
TARGET = "img/pn/ABC-123_1.png"


@pytest.fixture
def settings():
    return Settings(cloud_images_url="https://cloud.invalid", cloud_images_secret=SECRET)


@pytest.fixture
def png():
    output = BytesIO()
    Image.new("RGBA", (1200, 800), (10, 20, 30, 150)).save(output, "PNG")
    return output.getvalue()


@pytest.fixture
def storage(png):
    storage = MemoryStorage()
    storage.put_if_absent(SOURCE, png, "image/png")
    return storage


def signed(body, *, timestamp=None, request_id=None, secret=SECRET):
    timestamp = str(int(time.time())) if timestamp is None else timestamp
    request_id = request_id or uuid.uuid4().hex
    return {
        "content-type": "application/json",
        "x-cloud-timestamp": timestamp,
        "x-cloud-request-id": request_id,
        "x-cloud-signature": request_signature(secret, timestamp, request_id, body),
    }


def inspect_body(key=SOURCE):
    return canonical_body("inspect", {"key": key, "content_type": "image/png"})


def test_full_cloud_chain_preserves_original_and_real_hash(storage, png):
    cloud = FakeCloudImages(storage)
    info = cloud.inspect(SOURCE, "image/png")
    assert info.sha256 == hashlib.sha256(png).hexdigest()
    assert (info.width, info.height, info.bytes) == (1200, 800, len(png))
    cloud.copy(SOURCE, TARGET, info.source_etag, sha256=info.sha256, content_type="image/png")
    assert storage.objects[TARGET] == png
    storage.delete_staging(SOURCE)
    cloud.copy(SOURCE, TARGET, info.source_etag, sha256=info.sha256, content_type="image/png")
    cloud.thumbnail(
        TARGET, "thumb/pn/test.webp", expected_sha256=info.sha256, expected_bytes=info.bytes
    )
    with Image.open(BytesIO(storage.objects["thumb/pn/test.webp"])) as im:
        assert im.size == (600, 400) and im.mode == "RGBA"
    vision = cloud.recognition(TARGET, "image/png")
    with Image.open(BytesIO(storage.objects[vision.key])) as im:
        assert im.format == "JPEG" and im.mode == "RGB" and not im.getexif()
    assert vision.size_bytes <= 4 * 1024 * 1024
    assert storage.objects[TARGET] == png


def test_inspection_recomputes_sha_instead_of_trusting_object_metadata(storage, png):
    storage._hashes[SOURCE] = "0" * 64
    assert (
        FakeCloudImages(storage).inspect(SOURCE, "image/png").sha256
        == hashlib.sha256(png).hexdigest()
    )


def test_copy_rejects_changed_source_and_different_target(storage):
    cloud = FakeCloudImages(storage)
    info = cloud.inspect(SOURCE, "image/png")
    storage.objects[SOURCE] = b"changed"
    with pytest.raises(ObjectConflict):
        cloud.copy(SOURCE, TARGET, info.source_etag, sha256=info.sha256, content_type="image/png")
    storage.put_if_absent(TARGET, b"unrelated", "image/png")
    with pytest.raises(ObjectConflict):
        cloud.copy(SOURCE, TARGET, info.source_etag, sha256=info.sha256, content_type="image/png")


@pytest.mark.parametrize(
    "key", ["img/../x", "uploads//file", "uploads/a\\b", "http://x", "thumb/x"]
)
def test_invalid_keys(storage, key):
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage).inspect(key, "image/png")


@pytest.mark.parametrize(
    "limits",
    [
        {"max_bytes": 0},
        {"max_bytes": 21 * 1024 * 1024},
        {"max_bytes": True},
        {"max_pixels": 0},
        {"max_pixels": 40_000_001},
    ],
)
def test_hard_limits(storage, limits):
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage).inspect(SOURCE, "image/png", **limits)


def test_invalid_and_oversized(storage, png):
    cloud = FakeCloudImages(storage)
    with pytest.raises(ObjectTooLarge):
        cloud.inspect(SOURCE, "image/png", max_bytes=len(png) - 1)
    with pytest.raises(ImageValidationError):
        cloud.inspect(SOURCE, "image/jpeg")
    storage.objects[SOURCE] = b"fake png"
    with pytest.raises(ImageValidationError):
        cloud.inspect(SOURCE, "image/png")


def test_thumbnail_checks_persisted_hash(storage, png):
    storage.put_if_absent(TARGET, png, "image/png")
    with pytest.raises(ObjectConflict):
        FakeCloudImages(storage).thumbnail(TARGET, "thumb/pn/x.webp", expected_sha256="0" * 64)
    assert "thumb/pn/x.webp" not in storage.objects


def test_http_roundtrip_only_metadata(settings, storage, png):
    observed = []
    asgi = httpx.ASGITransport(app=create_cloud_app(settings, storage=storage))

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            data = await request.aread()
            observed.append(data)
            assert len(data) < 2048 and png not in data
            return await asgi.handle_async_request(request)

    cloud = HTTPCloudImages(settings, transport=Recording())
    info = cloud.inspect(SOURCE, "image/png")
    cloud.copy(SOURCE, TARGET, info.source_etag, sha256=info.sha256, content_type=info.content_type)
    cloud.thumbnail(
        TARGET, "thumb/pn/x.webp", expected_sha256=info.sha256, expected_bytes=info.bytes
    )
    # v2 前缀钉住 1600 边长编码代次：退回旧 vision/ 会经 put_if_absent 复用 2560 旧对象。
    assert cloud.recognition(TARGET, "image/png").key.startswith("vision/v2/")
    assert len(observed) == 4


@pytest.mark.parametrize("change", ["signature", "timestamp", "request_id", "body", "no_auth"])
def test_forgery_rejected_before_storage(settings, storage, monkeypatch, change):
    app = create_cloud_app(settings, storage=storage)
    monkeypatch.setattr(storage, "head", lambda *_: pytest.fail("unauthorized storage access"))
    body = inspect_body()
    headers = signed(body)
    if change == "signature":
        headers["x-cloud-signature"] = "0" * 64
    elif change == "timestamp":
        headers = signed(body, timestamp=str(int(time.time()) - 61))
    elif change == "request_id":
        headers["x-cloud-request-id"] = "unsafe"
    elif change == "body":
        body += b" "
    else:
        headers = {"content-type": "application/json"}
    with TestClient(app) as client:
        assert client.post("/v1/process", content=body, headers=headers).status_code == 401


def test_replay_is_idempotent_and_request_id_bound(settings, storage, monkeypatch):
    app = create_cloud_app(settings, storage=storage)
    original = app.state.cloud_runtime.dispatch
    count = 0

    def call(*args):
        nonlocal count
        count += 1
        return original(*args)

    monkeypatch.setattr(app.state.cloud_runtime, "dispatch", call)
    body = inspect_body()
    headers = signed(body)
    with TestClient(app) as client:
        first = client.post("/v1/process", content=body, headers=headers)
        assert first.status_code == 200
        assert client.post("/v1/process", content=body, headers=headers).json() == first.json()
        altered = inspect_body("uploads/another/ticket")
        assert (
            client.post(
                "/v1/process",
                content=altered,
                headers=signed(altered, request_id=headers["x-cloud-request-id"]),
            ).status_code
            == 409
        )
    assert count == 1


@pytest.mark.parametrize(
    "body",
    [
        b"x" * (16 * 1024 + 1),
        b"[]",
        b'{"operation":"fetch_url","arguments":{}}',
        b'{"operation":"inspect","arguments":[],"extra":true}',
    ],
)
def test_request_boundaries(settings, storage, body):
    with TestClient(create_cloud_app(settings, storage=storage)) as client:
        assert client.post("/v1/process", content=body, headers=signed(body)).status_code in {
            413,
            422,
        }


def test_slots_retained_after_timeout(settings):
    started, finish = threading.Event(), threading.Event()
    calls = 0
    lock = threading.Lock()

    class Blocking:
        def dispatch(self, operation, arguments):
            nonlocal calls
            with lock:
                calls += 1
                if calls == 2:
                    started.set()
            assert finish.wait(3)
            return {"ok": True}

    async def run():
        app = create_cloud_app(settings, runtime=Blocking())
        app.state.operation_timeout_seconds = 0.02
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://cloud.invalid"
        ) as client:
            body = canonical_body("thumbnail", {"source_key": TARGET, "target_key": "thumb/x"})

            async def invoke():
                return await client.post("/v1/process", content=body, headers=signed(body))

            first, second = await asyncio.gather(invoke(), invoke())
            assert started.is_set() and first.status_code == second.status_code == 504
            assert (await invoke()).status_code == 429
            finish.set()
            await asyncio.sleep(0.05)
            assert (await invoke()).status_code == 200

    try:
        asyncio.run(run())
    finally:
        finish.set()


@pytest.mark.parametrize(
    "url",
    [
        "http://cloud.invalid",
        "https://user:pass@cloud.invalid",
        "https://cloud.invalid?key=1",
        "https://cloud.invalid/path",
        "",
    ],
)
def test_invalid_config_no_fallback(settings, url):
    settings.cloud_images_url = url
    cloud = create_cloud_images(settings, MemoryStorage())
    assert isinstance(cloud, HTTPCloudImages)
    with pytest.raises(StorageNotConfigured):
        cloud.inspect(SOURCE, "image/png")


@pytest.mark.parametrize(
    ("status", "error", "exception"),
    [
        (404, "not_found", ObjectNotFound),
        (413, "too_large", ObjectTooLarge),
        (422, "invalid_image", ImageValidationError),
        (409, "conflict", ObjectConflict),
        (500, "anything private", StorageUnavailable),
    ],
)
def test_fixed_safe_errors(settings, status, error, exception):
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            status,
            stream=httpx.ByteStream(json.dumps({"error": error, "private": SECRET}).encode()),
        )
    )
    with pytest.raises(exception) as caught:
        HTTPCloudImages(settings, transport=transport).inspect(SOURCE, "image/png")
    assert SECRET not in str(caught.value) and "anything private" not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            302, headers={"location": "https://evil.invalid"}, stream=httpx.ByteStream(b"")
        ),
        httpx.Response(200, stream=httpx.ByteStream(b"x" * (64 * 1024 + 1))),
        httpx.Response(200, stream=httpx.ByteStream(b"[]")),
        httpx.Response(200, stream=httpx.ByteStream(b'{"sha256":"bad"}')),
    ],
)
def test_response_limits(settings, response):
    with pytest.raises(StorageUnavailable):
        HTTPCloudImages(settings, transport=httpx.MockTransport(lambda _: response)).inspect(
            SOURCE, "image/png"
        )


def test_total_timeout(settings):
    settings.cloud_images_timeout_seconds = 0.01

    async def stall(request):
        await asyncio.sleep(1)
        raise AssertionError("must cancel")

    with pytest.raises(StorageUnavailable, match="超时"):
        HTTPCloudImages(settings, transport=httpx.MockTransport(stall)).inspect(SOURCE, "image/png")


def test_unsupported_operation_not_url_fetcher(storage):
    with pytest.raises(ImageValidationError):
        LocalCloudImages(storage).dispatch("fetch_url", {"url": "http://169.254.169.254"})


@pytest.mark.parametrize("error_type", [ObjectNotFound, ObjectConflict])
@pytest.mark.parametrize("winner", ["same", "different", "missing"])
def test_copy_race_rechecks_completed_target(storage, png, monkeypatch, error_type, winner):
    cloud = FakeCloudImages(storage)
    info = cloud.inspect(SOURCE, "image/png")

    def copy_race(*args, **kwargs):
        if winner != "missing":
            storage.put_if_absent(TARGET, png if winner == "same" else b"wrong", "image/png")
        storage.delete_staging(SOURCE)
        raise error_type("source unavailable")

    monkeypatch.setattr(storage, "copy_if_absent", copy_race)
    kwargs = dict(sha256=info.sha256, content_type="image/png", expected_bytes=len(png))
    if winner == "same":
        cloud.copy(SOURCE, TARGET, info.source_etag, **kwargs)
        assert storage.objects[TARGET] == png
    elif winner == "different":
        with pytest.raises(ObjectConflict, match="内容不一致"):
            cloud.copy(SOURCE, TARGET, info.source_etag, **kwargs)
    else:
        with pytest.raises(error_type, match="source unavailable"):
            cloud.copy(SOURCE, TARGET, info.source_etag, **kwargs)


def test_existing_target_size_must_match_verified_source(storage, png):
    cloud = FakeCloudImages(storage)
    info = cloud.inspect(SOURCE, "image/png")
    storage.put_if_absent(TARGET, png, "image/png")
    with pytest.raises(ObjectConflict, match="内容不一致"):
        cloud.copy(
            SOURCE,
            TARGET,
            info.source_etag,
            sha256=info.sha256,
            content_type="image/png",
            expected_bytes=len(png) + 1,
        )
