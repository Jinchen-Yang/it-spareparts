"""图片均在内存创建，校验和缩略图测试无需数据库或外网。"""

import hashlib
import struct
from dataclasses import FrozenInstanceError
from io import BytesIO
from zlib import crc32

import pytest
from PIL import Image

from app.services.image_processing import (
    ImageValidationError,
    generate_thumbnail,
    inspect_image,
)


def image_bytes(image_format="PNG", *, size=(120, 80), mode="RGB", **save_options):
    with Image.new(mode, size) as image:
        output = BytesIO()
        image.save(output, format=image_format, **save_options)
        return output.getvalue()


@pytest.mark.parametrize(
    ("image_format", "content_type", "extension"),
    [("JPEG", "image/jpeg", "jpg"), ("PNG", "image/png", "png"), ("WEBP", "image/webp", "webp")],
)
def test_inspection_reports_actual_bytes_and_format(image_format, content_type, extension):
    data = image_bytes(image_format)
    original = bytes(data)
    info = inspect_image(data, content_type)
    assert info.sha256 == hashlib.sha256(data).hexdigest()
    assert (info.width, info.height, info.bytes) == (120, 80, len(data))
    assert (info.content_type, info.extension) == (content_type, extension)
    assert data == original
    with pytest.raises(FrozenInstanceError):
        info.width = 1


def test_declared_type_must_match_actual_image():
    with pytest.raises(ImageValidationError, match="实际格式与声明类型不一致"):
        inspect_image(image_bytes("PNG"), "image/jpeg")


@pytest.mark.parametrize("content_type", ["text/plain", "image/svg+xml", "image/gif", ""])
def test_unsupported_declared_types_are_rejected(content_type):
    with pytest.raises(ImageValidationError, match="仅支持"):
        inspect_image(image_bytes(), content_type)


@pytest.mark.parametrize("data", [b"", b"not an image", image_bytes("GIF"), image_bytes("BMP")])
def test_non_images_and_unsupported_actual_formats_are_rejected(data):
    with pytest.raises(ImageValidationError):
        inspect_image(data, "image/png")
    with pytest.raises(ImageValidationError):
        generate_thumbnail(data)


@pytest.mark.parametrize("image_format", ["JPEG", "PNG", "WEBP"])
def test_truncated_images_are_rejected(image_format):
    data = image_bytes(image_format, size=(500, 500))
    truncated = data[:-20]
    with pytest.raises(ImageValidationError, match="损坏"):
        inspect_image(truncated, f"image/{image_format.lower()}")
    with pytest.raises(ImageValidationError, match="损坏"):
        generate_thumbnail(truncated)


def test_png_bad_checksum_is_rejected_by_verify():
    data = bytearray(image_bytes())
    data[29] ^= 1  # IHDR 的 CRC，不影响解码后的像素内容。
    with pytest.raises(ImageValidationError, match="损坏"):
        inspect_image(bytes(data), "image/png")


def test_png_valid_checksum_with_bad_pixel_stream_is_rejected_by_load():
    data = image_bytes()
    start = data.index(b"IDAT")
    length = struct.unpack(">I", data[start - 4 : start])[0]
    corrupted = b"\x00" * length
    checksum = struct.pack(">I", crc32(b"IDAT" + corrupted))
    data = data[: start + 4] + corrupted + checksum + data[start + 4 + length + 4 :]
    with Image.open(BytesIO(data)) as image:
        image.verify()  # 结构合法，但 load 必须进一步拒绝损坏的压缩数据。
    with pytest.raises(ImageValidationError, match="损坏"):
        inspect_image(data, "image/png")


def test_file_size_limit_accepts_exact_boundary():
    data = image_bytes()
    assert inspect_image(data, "image/png", max_bytes=len(data)).bytes == len(data)
    with pytest.raises(ImageValidationError, match="文件大小"):
        inspect_image(data, "image/png", max_bytes=len(data) - 1)


def test_pixel_limit_accepts_exact_boundary():
    data = image_bytes(size=(120, 80))
    assert inspect_image(data, "image/png", max_pixels=9600).width == 120
    with pytest.raises(ImageValidationError, match="像素数"):
        inspect_image(data, "image/png", max_pixels=9599)
    with pytest.raises(ImageValidationError, match="像素数"):
        generate_thumbnail(data, max_pixels=9599)


def test_pillow_decompression_bomb_is_a_validation_error(monkeypatch):
    data = image_bytes(size=(120, 80))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 5000)
    with pytest.raises(ImageValidationError, match="像素数"):
        inspect_image(data, "image/png")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(ImageValidationError, match="像素数"):
        generate_thumbnail(data)


@pytest.mark.parametrize("image_format", ["PNG", "WEBP"])
def test_animated_images_are_rejected(image_format):
    output = BytesIO()
    with Image.new("RGB", (40, 30), "red") as first:
        with Image.new("RGB", (40, 30), "blue") as second:
            first.save(output, format=image_format, save_all=True, append_images=[second])
    data = output.getvalue()
    with pytest.raises(ImageValidationError, match="动画或多帧"):
        inspect_image(data, f"image/{image_format.lower()}")
    with pytest.raises(ImageValidationError, match="动画或多帧"):
        generate_thumbnail(data)


@pytest.mark.parametrize(
    ("size", "expected"),
    [((1200, 800), (600, 400)), ((800, 1200), (400, 600)), ((100, 50), (100, 50))],
)
def test_thumbnail_has_correct_size_and_webp_format(size, expected):
    data = image_bytes(size=size)
    with Image.open(BytesIO(generate_thumbnail(data))) as thumbnail:
        assert thumbnail.format == "WEBP"
        assert thumbnail.size == expected


def test_exif_rotation_changes_thumbnail_but_preserves_original():
    exif = Image.Exif()
    exif[274] = 6  # 顺时针旋转 90 度。
    data = image_bytes("JPEG", size=(1200, 800), exif=exif)
    original = bytes(data)
    info = inspect_image(data, "image/jpeg")
    assert (info.width, info.height) == (1200, 800)
    with Image.open(BytesIO(generate_thumbnail(data))) as thumbnail:
        assert thumbnail.size == (400, 600)
        assert thumbnail.getexif().get(274) in (None, 1)
    assert data == original
    with Image.open(BytesIO(data)) as image:
        assert image.size == (1200, 800)
        assert image.getexif()[274] == 6


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_thumbnail_preserves_transparency(mode):
    data = image_bytes(mode=mode, **({"transparency": 0} if mode == "P" else {}))
    with Image.open(BytesIO(generate_thumbnail(data))) as thumbnail:
        assert thumbnail.mode == "RGBA"
        assert thumbnail.getpixel((0, 0))[3] == 0


@pytest.mark.parametrize(("image_format", "mode"), [("PNG", "L"), ("JPEG", "CMYK")])
def test_thumbnail_accepts_grayscale_and_cmyk(image_format, mode):
    data = image_bytes(image_format, mode=mode)
    with Image.open(BytesIO(generate_thumbnail(data))) as thumbnail:
        assert thumbnail.mode == "RGB"
        assert thumbnail.size == (120, 80)
