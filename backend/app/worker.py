"""应用侧任务编排 worker；云端完成图片处理，本进程只交换指令和元数据。"""

import logging
import signal
import time
from threading import Event

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db import Database
from app.inbox_worker import InboxPool
from app.inbox_worker import recover_one as recover_inbox
from app.models import Image
from app.services.ai_image_recovery import recover_one as recover_ai_image
from app.services.alias_merges import process_one_merge
from app.services.bundles import run_bundle
from app.services.cloud_images import CloudImages, create_cloud_images
from app.services.cloud_service import CloudPaused, park_expired_jobs
from app.services.image_processing import ImageValidationError
from app.services.queue import claim_job, complete_job, defer_job, fail_job, renew_lease
from app.services.registration import recover_one
from app.services.resumable import cleanup_one
from app.services.storage import Storage, StorageError, create_storage

logger = logging.getLogger(__name__)
_last_catalog_refresh = 0.0
_last_catalog_import = 0.0
_background_lane = 0


def run_once(
    sessions: sessionmaker[Session],
    storage: Storage,
    cloud: CloudImages,
    *,
    settings: Settings | None = None,
    include_inbox: bool = True,
) -> bool:
    """可注入同一个真实或 fake 存储，处理一笔任务；无任务时返回 False。"""
    global _last_catalog_refresh, _last_catalog_import, _background_lane
    if settings is not None and time.monotonic() - _last_catalog_refresh >= 60:
        _last_catalog_refresh = time.monotonic()
        try:
            from app.services.itsp_catalog import sync_due_catalog

            sync_due_catalog(sessions, settings)
        except Exception as error:
            logger.warning("资料同步暂缓，异常类别=%s", type(error).__name__)
    if (
        settings is not None
        and settings.catalog_import_enabled
        and time.monotonic() - _last_catalog_import >= settings.catalog_import_interval_seconds
    ):
        _last_catalog_import = time.monotonic()
        try:
            from app.services.catalog_import import run_import

            run_import(sessions, settings, max_pages=settings.catalog_import_pages_per_tick)
        except Exception as error:
            # 页级失败已写入 catalog_import_run；这里只兜底数据库级异常类别。
            logger.warning("目录导入暂缓，异常类别=%s", type(error).__name__)
    ensure = getattr(cloud, "ensure_available", None)
    if ensure is not None:
        try:
            ensure()
        except CloudPaused:
            park_expired_jobs(sessions)
            # 仅整理持久等待态；cloud gate已暂停，inbox不会发起真实云操作。
            recover_inbox(sessions, cloud, storage, settings=settings)
            return False
    # 各类任务轮转；旧AI图片积压或大量清理不应永久压住员工图库。
    processors = [
        lambda: cleanup_one(sessions, storage),
        lambda: process_one_merge(sessions, storage, cloud, settings=settings),
        lambda: recover_ai_image(sessions, cloud, storage),
        lambda: recover_one(sessions, cloud, storage),
        lambda: _process_image_job(sessions, storage, cloud, settings),
    ]
    if include_inbox:
        processors.append(lambda: recover_inbox(sessions, cloud, storage, settings=settings))
    start = _background_lane % len(processors)
    for offset in range(len(processors)):
        index = (start + offset) % len(processors)
        if processors[index]():
            _background_lane = (index + 1) % len(processors)
            return True
    return False


def _process_image_job(sessions, storage, cloud, settings):
    with sessions.begin() as session:
        claim = claim_job(session)
    if claim is None:
        return False
    if claim.kind == "bundle":
        run_bundle(sessions, claim, cloud, settings or get_settings())
        return True
    try:
        with sessions() as session:
            image = session.get(Image, claim.image_id)
            if image is None or image.status == "deleted":
                with sessions.begin() as completion:
                    complete_job(completion, claim, None)
                return True
            key = image.oss_key
            sha256 = image.sha256
            expected_bytes = image.bytes
        with sessions.begin() as session:
            if not renew_lease(session, claim):
                return True
        thumb_key = f"thumb/{claim.pn_id}/{sha256}.webp"
        cloud.thumbnail(key, thumb_key, expected_sha256=sha256, expected_bytes=expected_bytes)
        with sessions.begin() as session:
            complete_job(session, claim, thumb_key)
    except CloudPaused as error:
        with sessions.begin() as session:
            defer_job(session, claim, error)
    except (StorageError, ImageValidationError) as error:
        with sessions.begin() as session:
            fail_job(session, claim, str(error))
    except Exception as error:
        # 不记录 OSS URL、凭据或原始网络异常，任务日志仅保留异常类别。
        message = f"缩略图任务执行异常（{type(error).__name__}）"
        logger.warning(message)
        with sessions.begin() as session:
            fail_job(session, claim, message)
    return True


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    stopping = Event()
    database = Database(settings)
    storage = create_storage(settings)
    cloud = create_cloud_images(settings, storage, sessions=database.sessions)
    pool = InboxPool(database.sessions, cloud, storage, settings=settings)

    def stop(*_):
        stopping.set()
        pool.stop_claiming()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    pool.start()
    logger.info("图片 worker 已启动，收件处理2槽、识别2槽")
    try:
        while not stopping.is_set():
            try:
                worked = run_once(
                    database.sessions, storage, cloud, settings=settings, include_inbox=False
                )
            except SQLAlchemyError:
                logger.warning("暂时无法访问任务队列，稍后重试")
                worked = False
            if not worked:
                stopping.wait(1)
    finally:
        pool.close()
        database.dispose()
        logger.info("worker 已收到终止信号，正常退出")


if __name__ == "__main__":
    main()
