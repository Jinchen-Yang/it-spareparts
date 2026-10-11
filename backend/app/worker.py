"""应用侧任务编排 worker；云端完成图片处理，本进程只交换指令和元数据。"""

import logging
import signal
from threading import Event

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db import Database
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


def run_once(
    sessions: sessionmaker[Session],
    storage: Storage,
    cloud: CloudImages,
    *,
    settings: Settings | None = None,
) -> bool:
    """可注入同一个真实或 fake 存储，处理一笔任务；无任务时返回 False。"""
    ensure = getattr(cloud, "ensure_available", None)
    if ensure is not None:
        try:
            ensure()
        except CloudPaused:
            park_expired_jobs(sessions)
            return False
    if cleanup_one(sessions, storage):
        return True
    if process_one_merge(sessions, storage, cloud):
        return True
    if recover_ai_image(sessions, cloud, storage):
        return True
    if recover_one(sessions, cloud, storage):
        return True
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
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    database = Database(settings)
    storage = create_storage(settings)
    cloud = create_cloud_images(settings, storage, sessions=database.sessions)
    logger.info("缩略图 worker 已启动")
    try:
        while not stopping.is_set():
            try:
                worked = run_once(database.sessions, storage, cloud, settings=settings)
            except SQLAlchemyError:
                logger.warning("暂时无法访问任务队列，稍后重试")
                worked = False
            if not worked:
                stopping.wait(1)
    finally:
        database.dispose()
        logger.info("worker 已收到终止信号，正常退出")


if __name__ == "__main__":
    main()
