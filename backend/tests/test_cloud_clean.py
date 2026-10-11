"""真实 OpenCV 修补离线验证：限制边缘面积、保护原图与贴码，并保持透明图。"""

import hashlib
from io import BytesIO

import httpx
import pytest
from PIL import Image, ImageDraw

from app.cloud_worker import LocalCloudImages, create_cloud_app
from app.config import Settings
from app.services.cloud_images import FakeCloudImages, HTTPCloudImages
from app.services.image_processing import ImageValidationError
from app.services.storage import MemoryStorage, ObjectConflict

SOURCE = "img/pn/photo.png"
TARGET = "uploads/ai/run/clean"
REGION = {"x": 0.82, "y": 0.84, "width": 0.12, "height": 0.06, "kind": "overlay_watermark"}


@pytest.fixture
def source():
    data = BytesIO()
    image = Image.new("RGBA", (1000, 800), (100, 140, 180, 255))
    drawer = ImageDraw.Draw(image)
    drawer.rectangle((0, 0, 80, 80), fill=(0, 0, 0, 0))
    drawer.rectangle((835, 683, 927, 710), fill="white")
    image.save(data, "PNG")
    storage = MemoryStorage()
    storage.put_if_absent(SOURCE, data.getvalue(), "image/png")
    kwargs = dict(
        expected_sha256=hashlib.sha256(data.getvalue()).hexdigest(),
        expected_bytes=len(data.getvalue()),
        content_type="image/png",
    )
    return storage, data.getvalue(), kwargs


def test_real_inpainting_retains_original_and_transparency_outside_region(source):
    storage, original, kwargs = source
    result = FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, [REGION], **kwargs)
    assert storage.objects[SOURCE] == original
    assert result.key == TARGET and result.sha256 != kwargs["expected_sha256"]
    with Image.open(BytesIO(storage.objects[result.key])) as image:
        assert image.getpixel((0, 0))[3] == 0
        assert image.getpixel((500, 400)) == (100, 140, 180, 255)
        r, g, b, a = image.getpixel((850, 695))
        assert abs(r - 100) < 10 and abs(g - 140) < 10 and abs(b - 180) < 10 and a == 255
    assert FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, [REGION], **kwargs) == result


@pytest.mark.parametrize(
    "region",
    [
        {**REGION, "kind": "product_label"},
        {**REGION, "kind": "uncertain"},
        {**REGION, "x": 0.4, "y": 0.4},
        {**REGION, "width": 0.4},
        {**REGION, "width": -0.1},
        {**REGION, "x": float("nan")},
        {**REGION, "x": True},
        {**REGION, "y": 1},
    ],
)
def test_unsafe_or_uncertain_regions_rejected_before_read(source, region, monkeypatch):
    storage, _, kwargs = source
    monkeypatch.setattr(
        storage, "head", lambda *_: pytest.fail("must validate regions before storage")
    )
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, [region], **kwargs)


def test_overlapping_and_total_area_rejected(source):
    storage, _, kwargs = source
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, [REGION, REGION], **kwargs)
    areas = [
        {"x": x, "y": 0, "width": 0.3, "height": 0.1, "kind": "overlay_watermark"} for x in (0, 0.4)
    ]
    with pytest.raises(ImageValidationError):
        FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, areas, **kwargs)


def test_transparent_watermark_region_is_not_destroyed(source):
    storage, _, kwargs = source
    region = dict(x=0, y=0, width=0.05, height=0.05, kind="overlay_watermark")
    with pytest.raises(ImageValidationError, match="透明"):
        FakeCloudImages(storage).clean_remote_image(SOURCE, TARGET, [region], **kwargs)
    assert TARGET not in storage.objects


def test_source_hash_and_target_fingerprint_cannot_drift(source):
    storage, _, kwargs = source
    cloud = FakeCloudImages(storage)
    with pytest.raises(ObjectConflict):
        cloud.clean_remote_image(
            SOURCE, TARGET, [REGION], **{**kwargs, "expected_sha256": "0" * 64}
        )
    cloud.clean_remote_image(SOURCE, TARGET, [REGION], **kwargs)
    with pytest.raises(ObjectConflict):
        cloud.clean_remote_image(SOURCE, TARGET, [{**REGION, "x": 0.83}], **kwargs)


def test_clean_http_transmits_only_metadata(source):
    storage, original, kwargs = source
    settings = Settings(cloud_images_url="https://cloud.invalid", cloud_images_secret="x" * 32)
    asgi = httpx.ASGITransport(app=create_cloud_app(settings, storage=storage))

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            body = await request.aread()
            assert len(body) < 2048 and original not in body
            return await asgi.handle_async_request(request)

    result = HTTPCloudImages(settings, transport=Recording()).clean_remote_image(
        SOURCE, TARGET, [REGION], **kwargs
    )
    assert result.key == TARGET and result.content_type == "image/png"


def test_discovery_and_import_http_share_same_safe_fetcher(source):
    from tests.test_cloud_import import FixtureNetwork, Response

    storage, original, _ = source
    network = FixtureNetwork(
        [
            Response(
                b'<meta property="og:image" content="/real.png">',
                headers={"Content-Type": "text/html"},
            ),
            Response(original, headers={"Content-Type": "image/png"}),
        ]
    )
    settings = Settings(cloud_images_url="https://cloud.invalid", cloud_images_secret="x" * 32)
    runtime = LocalCloudImages(storage, settings=settings, fetcher=network.fetcher())
    transport = httpx.ASGITransport(app=create_cloud_app(settings, runtime=runtime))
    cloud = HTTPCloudImages(settings, transport=transport)
    candidates = cloud.discover_remote_images("https://vendor.example/product")
    assert candidates[0].url == "https://vendor.example/real.png"
    result = cloud.import_remote_image(candidates[0].url, "uploads/ai/run/raw")
    assert result.sha256 == hashlib.sha256(original).hexdigest()


def test_pixel_rounding_cannot_erase_touching_product_label(source):
    storage, _, _ = source
    with Image.new("RGB", (1000, 800), "white") as image:
        ImageDraw.Draw(image).line((920, 672, 920, 719), fill="black", width=1)
        output = BytesIO()
        image.save(output, "PNG")
    data = output.getvalue()
    storage.objects[SOURCE] = data
    kwargs = dict(
        expected_sha256=hashlib.sha256(data).hexdigest(),
        expected_bytes=len(data),
        content_type="image/png",
    )
    mask = dict(x=0.82, y=0.84, width=0.1004, height=0.06, kind="overlay_watermark")
    label = dict(x=0.9204, y=0.84, width=0.02, height=0.06, kind="product_label")
    with pytest.raises(ImageValidationError, match="触及产品标签"):
        FakeCloudImages(storage).clean_remote_image(
            SOURCE, TARGET, [mask], protected_regions=[label], **kwargs
        )
    assert TARGET not in storage.objects
    with Image.open(BytesIO(storage.objects[SOURCE])) as image:
        assert image.getpixel((920, 690)) == (0, 0, 0)


def test_protected_region_guard_survives_http_transport(source):
    storage, original, kwargs = source
    settings = Settings(cloud_images_url="https://cloud.invalid", cloud_images_secret="x" * 32)
    cloud = HTTPCloudImages(
        settings, transport=httpx.ASGITransport(app=create_cloud_app(settings, storage=storage))
    )
    with pytest.raises(ImageValidationError):
        cloud.clean_remote_image(
            SOURCE, TARGET, [REGION], protected_regions=[{**REGION, "kind": "uncertain"}], **kwargs
        )
    assert storage.objects[SOURCE] == original and TARGET not in storage.objects
