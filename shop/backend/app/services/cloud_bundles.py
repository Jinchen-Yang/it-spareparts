"""只在同地域云运行端创建 ZIP；业务服务器只持有固定图片快照。"""

import hashlib
import math
import re
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import PurePosixPath
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from app.config import Settings
from app.services.cloud_images import (
    MAX_BUNDLE_ARCHIVE_BYTES,
    MAX_BUNDLE_CONTENT_BYTES,
    MAX_IMAGE_BYTES,
    CloudBundleArchive,
    CloudBundleFile,
    canonical_body,
    object_key,
)
from app.services.image_processing import (
    ImageValidationError,
    WatermarkUnavailable,
    apply_watermark,
    watermark_available,
)
from app.services.storage import (
    ObjectConflict,
    ObjectNotFound,
    ObjectTooLarge,
    Storage,
    StorageUnavailable,
)


def _files(value: list[CloudBundleFile] | list[dict]) -> list[CloudBundleFile]:
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ImageValidationError("每个下载包须含 1–100 张图片")
    result, names, keys = [], set(), set()
    for raw in value:
        try:
            item = CloudBundleFile(**raw) if isinstance(raw, dict) else raw
            if not isinstance(item, CloudBundleFile):
                raise ValueError
            object_key(item.key, ("img/",))
            if (
                not isinstance(item.sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)
                or type(item.size_bytes) is not int
                or not 1 <= item.size_bytes <= MAX_IMAGE_BYTES
                or not isinstance(item.filename, str)
                or not 1 <= len(item.filename) <= 240
                or item.filename in {".", ".."}
                or any(ord(c) < 32 or ord(c) == 127 or c in "/\\:" for c in item.filename)
                or PurePosixPath(item.filename).suffix.lower()
                not in {".jpg", ".jpeg", ".png", ".webp"}
                or item.filename.casefold() in names
                or item.key in keys
            ):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise ImageValidationError("下载包图片快照无效") from None
        names.add(item.filename.casefold())
        keys.add(item.key)
        result.append(item)
    if sum(item.size_bytes for item in result) > MAX_BUNDLE_CONTENT_BYTES:
        raise ObjectTooLarge("每个下载包的图片总大小不得超过 128 MiB")
    return result


def create_bundle(
    storage: Storage,
    settings: Settings,
    bundle_id: str,
    part_number: int,
    files: list[CloudBundleFile] | list[dict],
    *,
    watermark_text: str | None = None,
    timeout_seconds: float | None = None,
) -> CloudBundleArchive:
    try:
        bundle_id = str(uuid.UUID(bundle_id))
    except (ValueError, TypeError, AttributeError):
        raise ImageValidationError("下载任务标识无效") from None
    if type(part_number) is not int or not 1 <= part_number <= 1000:
        raise ImageValidationError("下载包序号无效")
    if timeout_seconds is None:
        timeout_seconds = settings.cloud_bundle_timeout_seconds
    if (
        type(timeout_seconds) not in {int, float}
        or not math.isfinite(timeout_seconds)
        or not 1 <= timeout_seconds <= settings.cloud_bundle_timeout_seconds
    ):
        raise ImageValidationError("下载包执行时间限制无效")
    entries = _files(files)
    if watermark_text is not None and (
        not isinstance(watermark_text, str)
        or not watermark_text.strip()
        or len(watermark_text) > 100
        or any(ord(c) < 32 or ord(c) == 127 for c in watermark_text)
    ):
        raise WatermarkUnavailable("水印文字无效")
    fingerprint = hashlib.sha256(
        canonical_body(
            "bundle-v1",
            {
                "bundle_id": bundle_id,
                "part_number": part_number,
                "files": [asdict(item) for item in entries],
                "watermark_text": watermark_text,
            },
        )
    ).hexdigest()
    key = f"bundle/{bundle_id}/part-{part_number}.zip"
    filename = f"图库-{bundle_id[:8]}-{part_number}.zip"

    def saved() -> CloudBundleArchive | None:
        try:
            metadata = storage.head(key)
        except ObjectNotFound:
            return None
        if (
            metadata.request_fingerprint != fingerprint
            or metadata.content_type != "application/zip"
            or not metadata.sha256
            or not 1 <= metadata.size_bytes <= MAX_BUNDLE_ARCHIVE_BYTES
        ):
            raise ObjectConflict("下载包快照已变化，不能覆盖现有结果")
        return CloudBundleArchive(key, metadata.size_bytes, metadata.sha256, filename)

    existing = saved()
    if existing is not None:
        return existing
    if watermark_text is not None and not watermark_available(
        watermark_text,
        settings.cloud_bundle_font_path,
    ):
        raise WatermarkUnavailable("水印字体未配置或缺少所需字形")
    deadline = time.monotonic() + timeout_seconds - min(10, timeout_seconds * 0.05)

    def check() -> None:
        if time.monotonic() >= deadline:
            raise StorageUnavailable("云端打包超时，请减少所选图片后重试")

    # ZIP_STORED 避免对已压缩的图片再压缩；每次仅保留一张图片，整个ZIP只在临时文件中。
    with tempfile.TemporaryFile(mode="w+b") as temporary:
        total_output = 0
        with ZipFile(temporary, "w", compression=ZIP_STORED, allowZip64=False) as archive:
            for item in entries:
                check()
                metadata = storage.head(item.key)
                if metadata.size_bytes != item.size_bytes:
                    raise ObjectConflict("原图大小与下载快照不一致")
                data = storage.read_limited(
                    item.key, item.size_bytes, source_etag=metadata.etag, check=check
                )
                if len(data) != item.size_bytes or hashlib.sha256(data).hexdigest() != item.sha256:
                    raise ObjectConflict("原图内容与下载快照不一致")
                if watermark_text is not None:
                    data = apply_watermark(
                        data, metadata.content_type, watermark_text, settings.cloud_bundle_font_path
                    )
                check()
                total_output += len(data)
                if total_output > MAX_BUNDLE_CONTENT_BYTES:
                    raise ObjectTooLarge("加水印后的下载包超过 128 MiB，请减少图片或下载原图")
                info = ZipInfo(item.filename, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_STORED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data)
        check()
        if temporary.tell() > MAX_BUNDLE_ARCHIVE_BYTES:
            raise ObjectTooLarge("下载包超过允许大小")
        storage.put_file_if_absent(
            key, temporary, "application/zip", request_fingerprint=fingerprint
        )
        check()
        result = saved()
        if result is None:
            raise StorageUnavailable("下载包保存尚未完成，请重试")
        return result
