"""云端受限水印修补：只处理已确认的边缘小区域，原图始终保留。"""

import hashlib
import math
import re
from io import BytesIO

from PIL import Image, ImageOps

from app.services.cloud_images import MAX_IMAGE_BYTES, canonical_body, object_key
from app.services.image_processing import ImageValidationError, inspect_image
from app.services.storage import ObjectConflict, ObjectNotFound, Storage


def _regions(regions: list[dict]) -> list[dict]:
    if not isinstance(regions, list) or not 1 <= len(regions) <= 5:
        raise ImageValidationError("水印修补仅支持 1–5 个已确认的小区域")
    clean, area = [], 0.0
    for item in regions:
        if not isinstance(item, dict) or set(item) != {"x", "y", "width", "height", "kind"}:
            raise ImageValidationError("水印区域参数无效")
        if item["kind"] != "overlay_watermark":
            raise ImageValidationError("不能修补型号贴码、产品标识或不确定区域")
        if any(
            type(item[key]) not in {int, float} or not math.isfinite(item[key])
            for key in ("x", "y", "width", "height")
        ):
            raise ImageValidationError("水印区域坐标无效")
        x, y, width, height = (float(item[key]) for key in ("x", "y", "width", "height"))
        if (
            not 0 <= x < 1
            or not 0 <= y < 1
            or width <= 0
            or height <= 0
            or x + width > 1
            or y + height > 1
            or width * height > 0.03
            or not (x + width <= 0.2 or x >= 0.8 or y + height <= 0.2 or y >= 0.8)
        ):
            raise ImageValidationError("水印修补仅限图片边缘 20% 内、单区面积不超过 3%")
        for old in clean:
            if min(x + width, old["x"] + old["width"]) > max(x, old["x"]) and min(
                y + height, old["y"] + old["height"]
            ) > max(y, old["y"]):
                raise ImageValidationError("水印修补区域不能重叠")
        area += width * height
        clean.append(dict(x=x, y=y, width=width, height=height, kind="overlay_watermark"))
    if area > 0.05:
        raise ImageValidationError("水印修补总面积不得超过图片的 5%")
    return clean


def _protected_regions(regions: list[dict] | None) -> list[dict]:
    if regions is None:
        return []
    if not isinstance(regions, list) or len(regions) > 20:
        raise ImageValidationError("产品保护区域无效")
    for item in regions:
        if (
            not isinstance(item, dict)
            or set(item) != {"x", "y", "width", "height", "kind"}
            or item["kind"] not in {"product_label", "uncertain"}
            or any(
                type(item[key]) not in {int, float} or not math.isfinite(item[key])
                for key in ("x", "y", "width", "height")
            )
        ):
            raise ImageValidationError("产品保护区域无效")
        if (
            not 0 <= item["x"] < 1
            or not 0 <= item["y"] < 1
            or item["width"] <= 0
            or item["height"] <= 0
            or item["x"] + item["width"] > 1
            or item["y"] + item["height"] > 1
        ):
            raise ImageValidationError("产品保护区域坐标无效")
    return regions


def _pixel_box(region: dict, width: int, height: int) -> tuple[int, int, int, int]:
    return (
        math.floor(region["x"] * width),
        math.floor(region["y"] * height),
        math.ceil((region["x"] + region["width"]) * width),
        math.ceil((region["y"] + region["height"]) * height),
    )


def clean_remote_image(
    storage: Storage,
    source_key: str,
    target_key: str,
    regions: list[dict],
    *,
    expected_sha256: str,
    expected_bytes: int,
    content_type: str,
    protected_regions: list[dict] | None = None,
):
    from app.services.cloud_images import RemoteImportedImage

    object_key(source_key, ("img/",))
    object_key(target_key, ("uploads/ai/",))
    allowed = _regions(regions)
    protected = _protected_regions(protected_regions)
    if (
        type(expected_bytes) is not int
        or not 1 <= expected_bytes <= MAX_IMAGE_BYTES
        or not isinstance(expected_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
    ):
        raise ImageValidationError("原图校验参数无效")
    fingerprint = hashlib.sha256(
        canonical_body(
            "clean-v1",
            {
                "source_key": source_key,
                "sha256": expected_sha256,
                "bytes": expected_bytes,
                "content_type": content_type,
                "regions": allowed,
                "protected_regions": protected,
            },
        )
    ).hexdigest()
    try:
        previous = storage.head(target_key)
    except ObjectNotFound:
        previous = None
    if previous is not None:
        if previous.request_fingerprint != fingerprint:
            raise ObjectConflict("水印修补目标已绑定其他处理")
        data = storage.read_limited(target_key, MAX_IMAGE_BYTES, source_etag=previous.etag)
        info = inspect_image(data, previous.content_type)
        return RemoteImportedImage(**info.__dict__, source_etag=previous.etag, key=target_key)
    metadata = storage.head(source_key)
    if metadata.size_bytes != expected_bytes:
        raise ObjectConflict("原图与水印处理快照不一致")
    data = storage.read_limited(source_key, expected_bytes, source_etag=metadata.etag)
    source = inspect_image(data, content_type)
    if source.sha256 != expected_sha256 or source.bytes != expected_bytes:
        raise ObjectConflict("原图与水印处理快照不一致")
    # 延迟加载 OpenCV；普通业务与识别路径不初始化大型图像修补依赖。
    import cv2
    import numpy as np

    cv2.setNumThreads(1)

    with Image.open(BytesIO(data)) as original, ImageOps.exif_transpose(original) as oriented:
        if min(oriented.size) < 64:
            raise ImageValidationError("图片过小，不适合自动修补水印")
        has_alpha = "A" in oriented.getbands() or "transparency" in oriented.info
        with oriented.convert("RGBA" if has_alpha else "RGB") as output:
            output.info.clear()
            # 模型坐标是连续值；实际掩膜向外取整会扩边，因此在像素坐标重查全部保护区。
            protected_boxes = [_pixel_box(item, output.width, output.height) for item in protected]
            for region in allowed:
                x1, y1, x2, y2 = _pixel_box(region, output.width, output.height)
                for px1, py1, px2, py2 in protected_boxes:
                    if x1 < px2 + 1 and x2 > px1 - 1 and y1 < py2 + 1 and y2 > py1 - 1:
                        raise ImageValidationError("水印修补像素范围触及产品标签或不确定区域")
            actual_area = sum(
                (
                    math.ceil((item["x"] + item["width"]) * output.width)
                    - math.floor(item["x"] * output.width)
                )
                * (
                    math.ceil((item["y"] + item["height"]) * output.height)
                    - math.floor(item["y"] * output.height)
                )
                for item in allowed
            )
            if actual_area / (output.width * output.height) > 0.05:
                raise ImageValidationError("实际像素修补总面积超过 5%")
            for region in allowed:
                x1, y1 = (
                    math.floor(region["x"] * output.width),
                    math.floor(region["y"] * output.height),
                )
                x2 = math.ceil((region["x"] + region["width"]) * output.width)
                y2 = math.ceil((region["y"] + region["height"]) * output.height)
                if (x2 - x1) * (y2 - y1) / (output.width * output.height) > 0.03:
                    raise ImageValidationError("实际像素修补范围超过安全限制")
                if has_alpha:
                    with output.crop((x1, y1, x2, y2)) as roi:
                        if roi.getchannel("A").getextrema() != (255, 255):
                            raise ImageValidationError("透明区域水印无法安全自动修补")
                crop = (
                    max(0, x1 - 6),
                    max(0, y1 - 6),
                    min(output.width, x2 + 6),
                    min(output.height, y2 + 6),
                )
                with output.crop(crop) as patch, patch.convert("RGB") as rgb:
                    pixels = np.array(rgb)
                    mask = np.zeros((patch.height, patch.width), dtype=np.uint8)
                    mask[y1 - crop[1] : y2 - crop[1], x1 - crop[0] : x2 - crop[0]] = 255
                    restored = cv2.inpaint(pixels, mask, 3, cv2.INPAINT_TELEA)
                    with Image.fromarray(restored) as repaired:
                        with repaired.crop(
                            (x1 - crop[0], y1 - crop[1], x2 - crop[0], y2 - crop[1])
                        ) as tile:
                            output.paste(tile, (x1, y1))
            result = BytesIO()
            image_format = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}[
                content_type
            ]
            options = {"quality": 95, "subsampling": 0} if image_format == "JPEG" else {}
            if image_format == "WEBP":
                options = {"lossless": True}
            output.save(result, format=image_format, **options)
    derived = result.getvalue()
    verified = inspect_image(derived, content_type)
    storage.put_file_if_absent(
        target_key, BytesIO(derived), content_type, request_fingerprint=fingerprint
    )
    saved = storage.head(target_key)
    if (
        saved.request_fingerprint != fingerprint
        or saved.sha256 != verified.sha256
        or saved.size_bytes != verified.bytes
        or saved.content_type != content_type
    ):
        raise ObjectConflict("水印修补目标内容不一致")
    return RemoteImportedImage(**verified.__dict__, source_etag=saved.etag, key=target_key)
