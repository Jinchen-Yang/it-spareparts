"""校验原始图片，生成缩略图与识别副本，始终保留原图不变。"""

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
_VISION_MAX_JPEG_BYTES = 4 * 1024 * 1024
_VISION_ENCODING_ATTEMPTS = ((2560, 90), (2560, 80), (2560, 70), (2048, 80), (1600, 80))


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


@contextmanager
def _validated_image(
    data: bytes,
    declared_content_type: str,
    *,
    max_bytes: int,
    max_pixels: int,
) -> Iterator[tuple[Image.Image, str]]:
    if max_bytes <= 0 or len(data) > max_bytes:
        raise ImageValidationError("图片文件大小超出限制")
    declared_content_type = declared_content_type.strip().lower()
    if declared_content_type not in {value[0] for value in _FORMATS.values()}:
        raise ImageValidationError("仅支持 JPEG、PNG、WebP 图片")
    with _decoded_image(data, max_pixels=max_pixels) as (image, image_format):
        content_type, _ = _FORMATS[image_format]
        if content_type != declared_content_type:
            raise ImageValidationError("图片实际格式与声明类型不一致")
        yield image, image_format


def inspect_image(
    data: bytes,
    declared_content_type: str,
    *,
    max_bytes: int = 20 * 1024 * 1024,
    max_pixels: int = 40_000_000,
) -> ImageInfo:
    """以真实内容校验文件；哈希和尺寸始终对应未经修改的原图。"""
    with _validated_image(
        data, declared_content_type, max_bytes=max_bytes, max_pixels=max_pixels
    ) as (image, image_format):
        content_type, extension = _FORMATS[image_format]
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


def prepare_vision_image(data: bytes, content_type: str) -> bytes:
    """从原图生成去元数据的白底 JPEG，保留识别所需细节并限制传输大小。"""
    with _validated_image(
        data, content_type, max_bytes=20 * 1024 * 1024, max_pixels=40_000_000
    ) as (image, _):
        with ImageOps.exif_transpose(image) as oriented:
            # 先缩小再合成，避免为最大 4000 万像素的原图创建多份 RGBA 副本。
            oriented.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
            # 新画布只接收像素，不继承原图的 EXIF、GPS、ICC 或注释。
            with Image.new("RGB", oriented.size, "white") as canvas:
                if "A" in oriented.getbands() or "transparency" in oriented.info:
                    with oriented.convert("RGBA") as rgba:
                        with rgba.getchannel("A") as alpha:
                            canvas.paste(rgba, mask=alpha)
                else:
                    with oriented.convert("RGB") as opaque:
                        canvas.paste(opaque)
                # 先降低质量，再缩小尺寸；不放大小图，不使用图库的 600px 缩略图。
                for max_edge, quality in _VISION_ENCODING_ATTEMPTS:
                    canvas.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    with BytesIO() as output:
                        canvas.save(output, format="JPEG", quality=quality, subsampling=0)
                        if output.tell() <= _VISION_MAX_JPEG_BYTES:
                            return output.getvalue()
    raise ImageValidationError("图片无法压缩到识别大小限制，请换一张贴码照片")
