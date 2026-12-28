"""云端 ZIP 的真实文件、快照幂等、中文水印及限额测试，全程离线。"""

import asyncio
import hashlib
import json
import uuid
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from PIL import Image

from app.cloud_worker import create_cloud_app
from app.config import Settings
from app.services import cloud_bundles
from app.services.cloud_images import (
    CloudBundleFile,
    FakeCloudImages,
    HTTPCloudImages,
    canonical_body,
    request_signature,
)
from app.services.image_processing import (
    ImageValidationError,
    WatermarkUnavailable,
    apply_watermark,
    watermark_available,
)
from app.services.storage import MemoryStorage, ObjectConflict, ObjectTooLarge, StorageUnavailable

FONT = str(Path(__file__).parent / "fixtures/fonts/ShopTestCJK.otf")
SECRET = "offline-bundle-authentication-secret-32"
BUNDLE_ID = "953d8a44-f9de-4e63-8b59-7a7ff26f0e5d"


@pytest.fixture
def settings():
    return Settings(
        cloud_bundle_font_path=FONT,
        cloud_images_url="https://cloud.invalid",
        cloud_images_secret=SECRET,
    )


@pytest.fixture
def storage_and_files():
    storage, files = MemoryStorage(), []
    for index, (format, mime, suffix) in enumerate(
        [
            ("PNG", "image/png", "png"),
            ("JPEG", "image/jpeg", "jpg"),
            ("WEBP", "image/webp", "webp"),
        ],
        1,
    ):
        with Image.new(
            "RGB" if format == "JPEG" else "RGBA",
            (1200, 800),
            (20, 60, 120) if format == "JPEG" else (20, 60, 120, 100),
        ) as im:
            output = BytesIO()
            im.save(output, format=format)
        data = output.getvalue()
        key = f"img/pn/中文PN_{index}.{suffix}"
        storage.put_if_absent(key, data, mime)
        files.append(
            CloudBundleFile(
                key, hashlib.sha256(data).hexdigest(), len(data), f"中文PN_{index}.{suffix}"
            )
        )
    return storage, files


def test_zip_exact_originals_and_repeat_without_reading_sources(
    settings, storage_and_files, monkeypatch
):
    storage, files = storage_and_files
    cloud = FakeCloudImages(storage, settings)
    result = cloud.bundle(BUNDLE_ID, 1, files)
    raw_zip = storage.objects[result.key]
    assert result.size_bytes == len(raw_zip)
    assert result.sha256 == hashlib.sha256(raw_zip).hexdigest()
    with ZipFile(BytesIO(raw_zip)) as zip:
        assert zip.namelist() == [item.filename for item in files]
        for item in files:
            assert zip.read(item.filename) == storage.objects[item.key]
    monkeypatch.setattr(
        storage, "read_limited", lambda *_a, **_kw: pytest.fail("repeat read source")
    )
    assert cloud.bundle(BUNDLE_ID, 1, files, timeout_seconds=1) == result


def test_bundle_rejects_changed_snapshot_for_existing_target(settings, storage_and_files):
    storage, files = storage_and_files
    cloud = FakeCloudImages(storage, settings)
    cloud.bundle(BUNDLE_ID, 1, files)
    with pytest.raises(ObjectConflict):
        cloud.bundle(BUNDLE_ID, 1, files[::-1])
    with pytest.raises(ObjectConflict):
        cloud.bundle(BUNDLE_ID, 1, files, watermark_text="官方图库")


@pytest.mark.parametrize("size_changes", [True, False])
def test_bundle_checks_actual_sha_and_size_not_metadata(settings, storage_and_files, size_changes):
    storage, files = storage_and_files
    original = storage.objects[files[0].key]
    storage.objects[files[0].key] = b"x" * (len(original) + int(size_changes))
    with pytest.raises(ObjectConflict):
        FakeCloudImages(storage, settings).bundle(BUNDLE_ID, 1, files)
    assert not any(key.startswith("bundle/") for key in storage.objects)


def test_chinese_watermark_changes_only_export_with_correct_formats(settings, storage_and_files):
    storage, files = storage_and_files
    originals = dict(storage.objects)
    result = FakeCloudImages(storage, settings).bundle(
        BUNDLE_ID, 1, files, watermark_text="官方图库"
    )
    with ZipFile(BytesIO(storage.objects[result.key])) as zip:
        for item in files:
            marked = zip.read(item.filename)
            assert marked != originals[item.key]
            assert storage.objects[item.key] == originals[item.key]
            with Image.open(BytesIO(marked)) as im:
                assert im.size == (1200, 800)
                assert not im.getexif()
                if item.filename.endswith((".png", ".webp")):
                    assert im.mode == "RGBA" and im.getpixel((0, 0))[3] == 100


@pytest.mark.parametrize("text,font", [("中文", "/missing.ttf"), ("𰻞", FONT), ("", FONT)])
def test_missing_font_or_glyph_is_not_silently_square(text, font, storage_and_files):
    storage, files = storage_and_files
    assert not watermark_available(text, font)
    with pytest.raises(WatermarkUnavailable):
        apply_watermark(storage.objects[files[0].key], "image/png", text, font)


@pytest.mark.parametrize(
    "filename", ["../a.png", "a/b.png", "a\\b.png", "a\x00.png", "a.exe", "C:a.png"]
)
def test_zip_cannot_write_unsafe_filenames(settings, storage_and_files, filename):
    storage, files = storage_and_files
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage, settings).bundle(
            BUNDLE_ID, 1, [replace(files[0], filename=filename)]
        )


@pytest.mark.parametrize(
    "kind", ["zero", "duplicate", "too_many", "bad_hash", "bad_key", "bad_part", "bad_id"]
)
def test_invalid_snapshot_limits(settings, storage_and_files, kind):
    storage, files = storage_and_files
    selected, bundle_id, part = files, BUNDLE_ID, 1
    if kind == "zero":
        selected = []
    elif kind == "duplicate":
        selected = [files[0], files[0]]
    elif kind == "too_many":
        selected = [files[0]] * 101
    elif kind == "bad_hash":
        selected = [replace(files[0], sha256="untrusted")]
    elif kind == "bad_key":
        selected = [replace(files[0], key="uploads/user/file")]
    elif kind == "bad_part":
        part = 0
    else:
        bundle_id = "not-uuid"
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage, settings).bundle(bundle_id, part, selected)


def test_total_bytes_limit_before_remote_reads(settings, storage_and_files, monkeypatch):
    storage, files = storage_and_files
    monkeypatch.setattr(cloud_bundles, "MAX_BUNDLE_CONTENT_BYTES", files[0].size_bytes - 1)
    monkeypatch.setattr(storage, "head", lambda *_: pytest.fail("read before bounds"))
    with pytest.raises(ObjectTooLarge):
        FakeCloudImages(storage, settings).bundle(BUNDLE_ID, 1, files)


def test_cloud_deadline_checked_before_source_read(settings, storage_and_files, monkeypatch):
    storage, files = storage_and_files
    readings = iter([0, 1000])
    monkeypatch.setattr(cloud_bundles.time, "monotonic", lambda: next(readings))
    with pytest.raises(StorageUnavailable, match="超时"):
        FakeCloudImages(storage, settings).bundle(BUNDLE_ID, 1, files)


def test_bundle_http_has_separate_deadline_and_metadata_only(settings, storage_and_files):
    storage, files = storage_and_files
    app = create_cloud_app(settings, storage=storage)
    app.state.operation_timeout_seconds = 0.000001
    asgi, seen = httpx.ASGITransport(app=app), []

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            data = await request.aread()
            assert request.url.path == "/v1/bundle"
            assert len(data) < 4096
            assert all(value not in data for value in storage.objects.values())
            seen.append(json.loads(data))
            return await asgi.handle_async_request(request)

    result = HTTPCloudImages(settings, transport=Recording()).bundle(BUNDLE_ID, 1, files)
    assert result.key in storage.objects and len(seen) == 1


def test_bundle_client_whole_deadline_cancels_http(settings, storage_and_files):
    _, files = storage_and_files

    async def block(request):
        await asyncio.sleep(2)
        raise AssertionError("deadline not enforced")

    with pytest.raises(StorageUnavailable, match="超时"):
        HTTPCloudImages(settings, transport=httpx.MockTransport(block)).bundle(
            BUNDLE_ID,
            1,
            files,
            timeout_seconds=1,
        )


def test_bundle_auth_signature_is_bound_to_dedicated_path(settings):
    import time

    from fastapi.testclient import TestClient

    body = canonical_body("bundle", {})
    timestamp, request_id = str(int(time.time())), uuid.uuid4().hex
    headers = {
        "content-type": "application/json",
        "x-cloud-timestamp": timestamp,
        "x-cloud-request-id": request_id,
        "x-cloud-signature": request_signature(SECRET, timestamp, request_id, body),
    }
    with TestClient(create_cloud_app(settings, storage=MemoryStorage())) as client:
        assert client.post("/v1/bundle", content=body, headers=headers).status_code == 401


def test_cloud_watermark_configuration_error_is_preserved_over_http(settings, storage_and_files):
    storage, files = storage_and_files
    settings.cloud_bundle_font_path = "/missing.ttf"
    transport = httpx.ASGITransport(app=create_cloud_app(settings, storage=storage))
    with pytest.raises(WatermarkUnavailable):
        HTTPCloudImages(settings, transport=transport).bundle(
            BUNDLE_ID,
            1,
            files,
            watermark_text="官方图库",
        )


def test_bundle_output_growth_is_checked_after_watermark(settings, storage_and_files, monkeypatch):
    storage, files = storage_and_files
    selected = [files[0]]
    monkeypatch.setattr(cloud_bundles, "MAX_BUNDLE_CONTENT_BYTES", files[0].size_bytes)
    monkeypatch.setattr(
        cloud_bundles, "apply_watermark", lambda *args: b"x" * (files[0].size_bytes + 1)
    )
    with pytest.raises(ObjectTooLarge):
        FakeCloudImages(storage, settings).bundle(BUNDLE_ID, 1, selected, watermark_text="官方图库")
    assert not any(key.startswith("bundle/") for key in storage.objects)


def test_normal_requests_keep_small_body_limit_while_bundle_is_separate(settings):
    import time

    from fastapi.testclient import TestClient

    body = canonical_body("bundle", {"padding": "x" * 17_000})
    timestamp, request_id = str(int(time.time())), uuid.uuid4().hex
    with TestClient(create_cloud_app(settings, storage=MemoryStorage())) as client:
        for path, expected in [("/v1/process", 413), ("/v1/bundle", 422)]:
            headers = {
                "content-type": "application/json",
                "x-cloud-timestamp": timestamp,
                "x-cloud-request-id": request_id,
                "x-cloud-signature": request_signature(
                    SECRET, timestamp, request_id, body, path=path
                ),
            }
            assert client.post(path, content=body, headers=headers).status_code == expected
