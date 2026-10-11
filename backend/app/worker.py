"""独立缩略图 worker；领取任务后释放数据库事务，再访问 OSS 和处理图片。"""

import logging
import signal
from threading import Event

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import Database
from app.models import Image
from app.services.image_processing import ImageValidationError, generate_thumbnail, inspect_image
from app.services.queue import claim_job, complete_job, fail_job, renew_lease
from app.services.storage import Storage, StorageError, create_storage

logger = logging.getLogger(__name__)


def run_once(sessions: sessionmaker[Session], storage: Storage) -> bool:
    """可注入同一个真实或 fake 存储，处理一笔任务；无任务时返回 False。"""
    with sessions.begin() as session:
        claim = claim_job(session)
    if claim is None:
        return False
    try:
        with sessions() as session:
            image = session.get(Image, claim.image_id)
            if image is None or image.status == "deleted":
                with sessions.begin() as completion:
                    complete_job(completion, claim, None)
                return True
            key = image.oss_key
            sha256 = image.sha256
            content_type = image.content_type
            expected_size = image.bytes

        original = storage.read_limited(key, max_bytes=20 * 1024 * 1024)
        info = inspect_image(original, content_type)
        if info.sha256 != sha256 or info.bytes != expected_size:
            raise ImageValidationError("存储中的原图与登记内容不一致")
        thumbnail = generate_thumbnail(original)
        with sessions.begin() as session:
            if not renew_lease(session, claim):
                return True
        thumb_key = f"thumb/{claim.pn_id}/{sha256}.webp"
        storage.put_if_absent(thumb_key, thumbnail, "image/webp")
        with sessions.begin() as session:
            complete_job(session, claim, thumb_key)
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
    logger.info("缩略图 worker 已启动")
    try:
        while not stopping.is_set():
            try:
                worked = run_once(database.sessions, storage)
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
