"""校验原始图片，并在不修改原图的前提下生成缩略图。"""

import hashlib
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

_FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
}


class ImageValidationError(ValueError):
    """可以直接向上传者展示的图片校验错误。"""


@dataclass(frozen=True)
class ImageInfo:
    sha256: str
    width: int
    height: int
    bytes: int
    content_type: str
    extension: str


@contextmanager
def _decoded_image(data: bytes, *, max_pixels: int) -> Iterator[tuple[Image.Image, str]]:
    if max_pixels <= 0:
        raise ImageValidationError("图片像素限制必须大于零")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=list(_FORMATS)) as image:
                image_format = image.format
                if image_format not in _FORMATS:
                    raise ImageValidationError("仅支持 JPEG、PNG、WebP 图片")
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > max_pixels:
                    raise ImageValidationError("图片像素数超出限制")
                if getattr(image, "n_frames", 1) != 1:
                    raise ImageValidationError("暂不支持动画或多帧图片")
                image.verify()
            # verify 不保证所有格式的像素数据可解码；重新打开后完整读取。
            with Image.open(BytesIO(data), formats=[image_format]) as image:
                image.load()
                yield image, image_format
    except ImageValidationError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ImageValidationError("图片像素数超出限制") from error
    except (OSError, SyntaxError, ValueError, EOFError) as error:
        raise ImageValidationError("图片格式不支持或文件已损坏") from error


def inspect_image(
    data: bytes,
    declared_content_type: str,
    *,
    max_bytes: int = 20 * 1024 * 1024,
    max_pixels: int = 40_000_000,
) -> ImageInfo:
    """以真实内容校验文件；哈希和尺寸始终对应未经修改的原图。"""
    if max_bytes <= 0 or len(data) > max_bytes:
        raise ImageValidationError("图片文件大小超出限制")
    declared_content_type = declared_content_type.strip().lower()
    if declared_content_type not in {value[0] for value in _FORMATS.values()}:
        raise ImageValidationError("仅支持 JPEG、PNG、WebP 图片")
    with _decoded_image(data, max_pixels=max_pixels) as (image, image_format):
        content_type, extension = _FORMATS[image_format]
        if content_type != declared_content_type:
            raise ImageValidationError("图片实际格式与声明类型不一致")
        return ImageInfo(
            sha256=hashlib.sha256(data).hexdigest(),
            width=image.width,
            height=image.height,
            bytes=len(data),
            content_type=content_type,
            extension=extension,
        )


def generate_thumbnail(data: bytes, *, max_pixels: int = 40_000_000) -> bytes:
    """校正方向，生成长边不超过 600px 的 WebP；保留透明通道。"""
    with _decoded_image(data, max_pixels=max_pixels) as (image, _):
        with ImageOps.exif_transpose(image) as oriented:
            mode = (
                "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
            )
            with oriented.convert(mode) as thumbnail:
                thumbnail.thumbnail((600, 600), Image.Resampling.LANCZOS)
                output = BytesIO()
                thumbnail.save(output, format="WEBP", quality=85, method=4)
                return output.getvalue()
