"""应用端只拆分固定清单、续租并调用云端 ZIP，不读取任何图片或压缩包字节。"""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace

from sqlalchemy import select

from app.bundle_schemas import MAX_BUNDLE_BYTES, MAX_BUNDLE_IMAGES, MAX_PART_BYTES, MAX_PART_IMAGES
from app.config import Settings
from app.models import BundleRequest, now_utc
from app.services.cloud_images import CloudImages
from app.services.cloud_service import CloudPaused
from app.services.image_names import image_filename
from app.services.queue import ClaimedJob, complete_bundle, defer_job, fail_job, renew_lease
from app.services.storage import ObjectConflict, ObjectNotFound, ObjectTooLarge, StorageUnavailable

logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 30
ZIP_OVERHEAD_BYTES = 1024**2


class BundleFailure(Exception):
    def __init__(self, code: str, *, permanent: bool = False):
        self.code = code
        self.permanent = permanent
        super().__init__(code)


@dataclass(frozen=True)
class BundleSnapshot:
    id: object
    pn_display: str
    images: list[dict]
    watermark_text: str | None


def split_parts(images: list[dict]) -> list[list[dict]]:
    if not images or len(images) > MAX_BUNDLE_IMAGES:
        raise BundleFailure("bundle_limit", permanent=True)
    total = sum(image["bytes"] for image in images)
    if total > MAX_BUNDLE_BYTES:
        raise BundleFailure("bundle_limit", permanent=True)
    parts, part, size = [], [], 0
    for image in images:
        if not 0 < image["bytes"] <= 20 * 1024**2:
            raise BundleFailure("bundle_limit", permanent=True)
        if part and (len(part) == MAX_PART_IMAGES or size + image["bytes"] > MAX_PART_BYTES):
            parts.append(part)
            part, size = [], 0
        part.append(image)
        size += image["bytes"]
    if part:
        parts.append(part)
    return parts


@contextmanager
def _heartbeat(sessions, claim: ClaimedJob):
    stopping, lost = Event(), Event()

    def renew():
        while not stopping.wait(HEARTBEAT_SECONDS):
            try:
                with sessions.begin() as session:
                    if not renew_lease(session, claim):
                        lost.set()
                        return
            except Exception:
                # 无法确认租约就不再提交；云端同快照操作仍可由新租约幂等接管。
                lost.set()
                return

    worker = Thread(target=renew, name="bundle-lease", daemon=True)
    worker.start()
    try:
        yield lost
    finally:
        stopping.set()
        worker.join(timeout=6)
        if worker.is_alive():
            lost.set()


def _failure(error: Exception) -> BundleFailure:
    from app.services.cloud_images import WatermarkUnavailable
    from app.services.image_processing import ImageValidationError

    if isinstance(error, BundleFailure):
        return error
    if isinstance(error, WatermarkUnavailable):
        return BundleFailure("bundle_watermark_unavailable", permanent=True)
    if isinstance(error, ObjectConflict):
        return BundleFailure("bundle_source_mismatch", permanent=True)
    if isinstance(error, ObjectTooLarge):
        return BundleFailure("bundle_limit", permanent=True)
    if isinstance(error, ObjectNotFound):
        return BundleFailure("bundle_source_unavailable")
    if isinstance(error, ImageValidationError):
        return BundleFailure("bundle_source_mismatch", permanent=True)
    if isinstance(error, (StorageUnavailable, TimeoutError)):
        return BundleFailure("bundle_timeout")
    return BundleFailure("bundle_failed")


def run_bundle(sessions, claim: ClaimedJob, cloud: CloudImages, settings: Settings) -> None:
    from app.services.cloud_images import CloudBundleFile

    started = monotonic()
    try:
        with sessions.begin() as session:
            bundle = session.scalar(
                select(BundleRequest).where(BundleRequest.job_id == claim.id).with_for_update()
            )
            if bundle is None:
                raise BundleFailure("bundle_failed", permanent=True)
            now = now_utc()
            if bundle.created_at + timedelta(days=1) <= now:
                raise BundleFailure("bundle_expired", permanent=True)
            if bundle.deadline_at is None:
                bundle.deadline_at = now + timedelta(seconds=settings.bundle_job_timeout_seconds)
            remaining_budget = (bundle.deadline_at - now).total_seconds()
            if remaining_budget <= 1:
                raise BundleFailure("bundle_timeout", permanent=True)
            snapshot = BundleSnapshot(
                bundle.id,
                bundle.pn_display,
                bundle.images,
                bundle.watermark_text if bundle.watermark else None,
            )
        parts = split_parts(snapshot.images)
        archives = []
        total_archive_bytes = 0
        with _heartbeat(sessions, claim) as lost:
            for number, images in enumerate(parts, start=1):
                if lost.is_set():
                    return
                remaining = remaining_budget - (monotonic() - started)
                if remaining <= 1:
                    raise BundleFailure("bundle_timeout", permanent=True)
                with sessions.begin() as session:
                    if not renew_lease(session, claim):
                        return
                archive = cloud.bundle(
                    str(snapshot.id),
                    number,
                    [
                        CloudBundleFile(
                            key=image["oss_key"],
                            sha256=image["sha256"],
                            size_bytes=image["bytes"],
                            filename=image["filename"],
                        )
                        for image in images
                    ],
                    watermark_text=snapshot.watermark_text,
                    timeout_seconds=min(remaining, settings.cloud_bundle_timeout_seconds),
                )
                if lost.is_set():
                    return
                if monotonic() - started >= remaining_budget:
                    raise BundleFailure("bundle_timeout", permanent=True)
                total_archive_bytes += archive.size_bytes
                if total_archive_bytes > MAX_BUNDLE_BYTES + len(parts) * ZIP_OVERHEAD_BYTES:
                    raise BundleFailure("bundle_limit", permanent=True)
                archives.append(
                    {
                        "part": number,
                        "filename": image_filename(
                            SimpleNamespace(pn_display=snapshot.pn_display),
                            number,
                            "zip",
                        ),
                        "image_count": len(images),
                        "bytes": archive.size_bytes,
                        "oss_key": archive.key,
                        "sha256": archive.sha256,
                    }
                )
            with sessions.begin() as session:
                complete_bundle(session, claim, snapshot.id, archives)
    except CloudPaused as error:
        with sessions.begin() as session:
            defer_job(session, claim, error)
    except Exception as error:
        failure = _failure(error)
        if not isinstance(
            error,
            (BundleFailure, ObjectConflict, ObjectNotFound, ObjectTooLarge, StorageUnavailable),
        ):
            logger.warning("云端打包未完成（%s）", type(error).__name__)
        with sessions.begin() as session:
            fail_job(session, claim, failure.code, permanent=failure.permanent)
