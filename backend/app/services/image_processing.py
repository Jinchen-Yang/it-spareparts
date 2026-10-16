"""校验原始图片，生成缩略图与识别副本，始终保留原图不变。"""

import hashlib
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from fontTools.ttLib import TTFont, TTLibError
from PIL import Image, ImageDraw, ImageFont, ImageOps

_FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
}
_VISION_MAX_JPEG_BYTES = 4 * 1024 * 1024
# 贴码照片的 PN 文字在 1600px 长边已足够 OCR/视觉读取；更小的图显著降低
# 云端处理与模型下载耗时（生产实测 2560px 约 1.5-1.9s，1280px 约 0.9-1.1s）。
_VISION_ENCODING_ATTEMPTS = ((1600, 85), (1600, 75), (1280, 80))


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
            # 先缩小再合成，避免为最大 4000 万像素的原图创建多份 RGBA 副本；
            # 中间副本不超过首个编码档的长边，后续档只会更小。
            oriented.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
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


class WatermarkUnavailable(ImageValidationError):
    """水印文字或字体缺失时拒绝处理，绝不生成乱码图。"""


@lru_cache(maxsize=32)
def _watermark_font_available(
    font_path: str, file_size: int, modified_ns: int, changed_ns: int, text: str
) -> bool:
    # stat 字段参与缓存键，配置或字体更新后重新检查；不共享可变的 FreeType 渲染对象。
    try:
        with TTFont(font_path, fontNumber=0, lazy=True) as font:
            cmap = font.getBestCmap() or {}
            if any(
                character not in cmap or cmap[character] == ".notdef"
                for character in map(ord, text)
            ):
                return False
        ImageFont.truetype(font_path, size=16)
        return True
    except (OSError, ValueError, TTLibError):
        return False


def _watermark_config_available(text: str, font_path: str) -> bool:
    text = text.strip()
    if not text or len(text) > 100 or not font_path:
        return False
    try:
        path = Path(font_path).resolve(strict=True)
        stat = path.stat()
        return _watermark_font_available(
            str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, text
        )
    except (OSError, ValueError):
        return False


def watermark_available(text: str, font_path: str) -> bool:
    """验证实际字形完整；中文缺字不能静默渲染为方框。"""
    return _watermark_config_available(text, font_path)


def _watermark_layer(text: str, font_path: str, size: tuple[int, int]) -> Image.Image:
    width, height = size
    max_width, max_height = max(1, int(width * 0.45)), max(1, int(height * 0.08))
    font_size = max(1, min(72, int(height * 0.035)))
    while True:
        try:
            font = ImageFont.truetype(font_path, size=font_size)
        except (OSError, ValueError) as error:
            raise WatermarkUnavailable("水印字体不可用，请联系管理员") from error
        stroke = max(1, font_size // 16)
        left, top, right, bottom = font.getbbox(text, stroke_width=stroke)
        text_width, text_height = right - left, bottom - top
        if 0 < text_width <= max_width and 0 < text_height <= max_height:
            break
        if font_size == 1:
            raise ImageValidationError("图片太小，无法添加完整水印")
        font_size = max(1, int(font_size * 0.8))
    layer = Image.new("RGBA", (text_width, text_height))
    ImageDraw.Draw(layer).text(
        (-left, -top),
        text,
        font=font,
        fill=(255, 255, 255, 190),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0, 150),
    )
    return layer


def apply_watermark(data: bytes, content_type: str, text: str, font_path: str) -> bytes:
    """导出时给副本右下角添加我方水印，保留格式及透明背景，原图不变。"""
    text = text.strip()
    if not _watermark_config_available(text, font_path):
        raise WatermarkUnavailable("水印文字或字体未配置完整，请联系管理员")
    with _validated_image(
        data, content_type, max_bytes=20 * 1024 * 1024, max_pixels=40_000_000
    ) as (image, image_format):
        # 仅调整已经解码的内存图片，不修改作为输入的原始字节。
        ImageOps.exif_transpose(image, in_place=True)
        alpha = "A" in image.getbands() or "transparency" in image.info
        mode = "RGBA" if image_format != "JPEG" and alpha else "RGB"
        with image.convert(mode) as canvas:
            canvas.info.clear()
            with _watermark_layer(text, font_path, canvas.size) as layer:
                margin = max(1, min(canvas.size) // 50)
                x = max(0, canvas.width - layer.width - margin)
                y = max(0, canvas.height - layer.height - margin)
                region = (x, y, x + layer.width, y + layer.height)
                # 只为水印区域合成 RGBA，避免分配整张图片大小的透明图层。
                with canvas.crop(region) as cropped:
                    with cropped.convert("RGBA") as background:
                        with Image.alpha_composite(background, layer) as combined:
                            with combined.convert(mode) as patch:
                                canvas.paste(patch, (x, y))
            with BytesIO() as output:
                options = {"quality": 92, "subsampling": 0} if image_format == "JPEG" else {}
                if image_format == "WEBP":
                    options = {"lossless": True}
                canvas.save(output, format=image_format, **options)
                if output.tell() > 20 * 1024 * 1024:
                    raise ImageValidationError("加水印后的图片超过 20 MiB，请选择原图下载")
                return output.getvalue()
