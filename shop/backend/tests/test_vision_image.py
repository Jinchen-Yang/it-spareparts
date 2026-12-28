"""识别图片副本的纯内存测试，不调用模型或外部存储。"""

import hashlib
import random
import struct
from io import BytesIO
from zlib import crc32

import pytest
from PIL import Image

from app.services.image_processing import ImageValidationError, prepare_vision_image


def encoded_image(image_format="PNG", *, size=(120, 80), mode="RGB", color=0, **options):
    with Image.new(mode, size, color) as image:
        with BytesIO() as output:
            image.save(output, format=image_format, **options)
            return output.getvalue()


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((4000, 2000), (1600, 800)),
        ((2000, 4000), (800, 1600)),
        ((2560, 2560), (1600, 1600)),
        ((1700, 1000), (1600, 941)),
        ((1600, 900), (1600, 900)),
        ((120, 80), (120, 80)),
        ((1, 1), (1, 1)),
    ],
)
def test_vision_copy_preserves_aspect_ratio_without_upscaling(size, expected):
    data = encoded_image(size=size)
    result = prepare_vision_image(data, "image/png")
    assert len(result) <= 4 * 1024 * 1024
    with Image.open(BytesIO(result)) as image:
        image.load()
        assert image.format == "JPEG"
        assert image.mode == "RGB"
        assert image.size == expected


@pytest.mark.parametrize(
    ("image_format", "mime", "mode"),
    [("JPEG", "image/jpeg", "CMYK"), ("PNG", "image/png", "L"), ("WEBP", "image/webp", "RGB")],
)
def test_vision_accepts_supported_formats_and_color_modes(image_format, mime, mode):
    result = prepare_vision_image(encoded_image(image_format, mode=mode), mime)
    with Image.open(BytesIO(result)) as image:
        image.load()
        assert image.format == "JPEG"
        assert image.mode == "RGB"
        assert image.size == (120, 80)


@pytest.mark.parametrize(
    ("mode", "color", "options", "expected"),
    [
        ("RGBA", (0, 0, 0, 0), {}, (255, 255, 255)),
        ("RGBA", (255, 0, 0, 128), {}, (255, 127, 127)),
        ("LA", (0, 128), {}, (127, 127, 127)),
        ("P", 0, {"transparency": 0}, (255, 255, 255)),
        ("RGB", (0, 0, 0), {"transparency": (0, 0, 0)}, (255, 255, 255)),
    ],
)
def test_transparency_is_composited_on_white(mode, color, options, expected):
    data = encoded_image(mode=mode, color=color, **options)
    with Image.open(BytesIO(prepare_vision_image(data, "image/png"))) as image:
        actual = image.getpixel((60, 40))
        assert actual == pytest.approx(expected, abs=3)


@pytest.mark.parametrize(
    ("orientation", "size", "black_corner"),
    [
        (1, (100, 50), "top_left"),
        (2, (100, 50), "top_right"),
        (3, (100, 50), "bottom_right"),
        (4, (100, 50), "bottom_left"),
        (5, (50, 100), "top_left"),
        (6, (50, 100), "top_right"),
        (7, (50, 100), "bottom_right"),
        (8, (50, 100), "bottom_left"),
    ],
)
def test_exif_rotation_and_mirroring_are_applied_to_pixels(orientation, size, black_corner):
    exif = Image.Exif()
    exif[274] = orientation
    with Image.new("RGB", (100, 50), "white") as original:
        original.paste("black", (0, 0, 20, 20))
        with BytesIO() as output:
            original.save(output, format="JPEG", quality=95, exif=exif)
            data = output.getvalue()
    with Image.open(BytesIO(prepare_vision_image(data, "image/jpeg"))) as image:
        assert image.size == size
        corners = {
            "top_left": (10, 10),
            "top_right": (size[0] - 11, 10),
            "bottom_left": (10, size[1] - 11),
            "bottom_right": (size[0] - 11, size[1] - 11),
        }
        for name, position in corners.items():
            pixel = image.getpixel(position)
            assert all(value < 20 if name == black_corner else value > 235 for value in pixel)
        assert not image.getexif()


def test_metadata_is_removed_from_copy_but_original_stays_intact():
    exif = Image.Exif()
    exif[274] = 6
    exif[271] = "synthetic-camera"
    exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0)}
    data = encoded_image(
        "JPEG",
        exif=exif,
        icc_profile=b"synthetic-icc-profile",
        comment=b"synthetic-private-comment",
    )
    original_hash = hashlib.sha256(data).hexdigest()
    with Image.open(BytesIO(data)) as original:
        assert original.getexif().get_ifd(34853)[1] == "N"
        assert original.info["icc_profile"] == b"synthetic-icc-profile"
        assert original.info["comment"] == b"synthetic-private-comment"
    result = prepare_vision_image(data, "image/jpeg")
    with Image.open(BytesIO(result)) as image:
        assert not image.getexif()
        assert {"exif", "icc_profile", "comment", "xmp"}.isdisjoint(image.info)
        assert image.size == (80, 120)
    assert hashlib.sha256(data).hexdigest() == original_hash
    with Image.open(BytesIO(data)) as original:
        assert original.size == (120, 80)
        assert original.getexif()[274] == 6
        assert original.getexif()[271] == "synthetic-camera"
        assert original.getexif().get_ifd(34853)[1] == "N"


@pytest.mark.parametrize("mime", ["image/jpeg", "image/webp"])
def test_declared_mime_must_match_real_bytes(mime):
    with pytest.raises(ImageValidationError, match="实际格式与声明类型不一致"):
        prepare_vision_image(encoded_image("PNG"), mime)


@pytest.mark.parametrize("mime", ["image/svg+xml", "image/gif", "text/plain", ""])
def test_unsupported_mime_is_rejected(mime):
    with pytest.raises(ImageValidationError, match="仅支持"):
        prepare_vision_image(encoded_image(), mime)


@pytest.mark.parametrize("data", [b"", b"not an image", encoded_image("GIF")])
def test_invalid_or_unsupported_image_is_rejected(data):
    with pytest.raises(ImageValidationError):
        prepare_vision_image(data, "image/png")


@pytest.mark.parametrize("image_format", ["JPEG", "PNG", "WEBP"])
def test_truncated_image_is_rejected(image_format):
    data = encoded_image(image_format)
    with pytest.raises(ImageValidationError, match="损坏"):
        prepare_vision_image(data[:-20], f"image/{image_format.lower()}")


def test_20_mib_source_limit_is_checked_before_decode():
    with pytest.raises(ImageValidationError, match="文件大小"):
        prepare_vision_image(b"x" * (20 * 1024 * 1024 + 1), "image/png")


def test_40_million_pixel_source_limit_is_checked_before_decode():
    data = encoded_image()
    # 合法 IHDR 和 CRC 声明超限尺寸，不分配一张 4000 万像素测试图片。
    header = struct.pack(">II", 8001, 5000) + data[24:29]
    data = data[:16] + header + struct.pack(">I", crc32(b"IHDR" + header)) + data[33:]
    with pytest.raises(ImageValidationError, match="像素数"):
        prepare_vision_image(data, "image/png")


@pytest.mark.parametrize("image_format", ["PNG", "WEBP"])
def test_animated_images_are_rejected(image_format):
    with Image.new("RGB", (40, 30), "red") as first:
        with Image.new("RGB", (40, 30), "blue") as second:
            with BytesIO() as output:
                first.save(output, format=image_format, save_all=True, append_images=[second])
                data = output.getvalue()
    with pytest.raises(ImageValidationError, match="动画或多帧"):
        prepare_vision_image(data, f"image/{image_format.lower()}")


def test_detailed_large_image_is_encoded_within_four_mib():
    # 固定噪声使高质量 JPEG 超限，实际验证降质量/缩尺寸后的大小和可解码性。
    pixels = random.Random(42).randbytes(2560 * 2560 * 3)
    with Image.frombytes("RGB", (2560, 2560), pixels) as original:
        with BytesIO() as output:
            original.save(output, format="PNG")
            data = output.getvalue()
    assert len(data) < 20 * 1024 * 1024
    result = prepare_vision_image(data, "image/png")
    assert len(result) <= 4 * 1024 * 1024
    with Image.open(BytesIO(result)) as image:
        image.load()
        assert image.format == "JPEG"
        assert image.width == image.height
        assert 600 < image.width <= 1600


def test_encoding_failure_has_bounded_attempts(monkeypatch):
    data = encoded_image()
    attempts = []

    def oversized_jpeg(image, output, *, format, quality, **kwargs):
        assert format == "JPEG"
        attempts.append((image.size, quality))
        assert len(attempts) <= 3
        output.write(b"x" * (4 * 1024 * 1024 + 1))

    monkeypatch.setattr(Image.Image, "save", oversized_jpeg)
    with pytest.raises(ImageValidationError, match="无法压缩到识别大小限制"):
        prepare_vision_image(data, "image/png")
    assert len(attempts) == 3
    assert all(size == (120, 80) for size, _ in attempts)
