"""独立原生表格同步进程，与图片/AI队列分离；SIGTERM等待当前行事务完成。"""

import argparse
import json
import logging
import signal
from threading import Event
from time import monotonic
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import Database
from app.services.nocodb_bridge import (
    bootstrap,
    projection_status,
    refresh_projection,
    republish_projection,
    sync_one,
)
from app.services.nocodb_projection import grant_mapped_editor, projection_engine

logger = logging.getLogger(__name__)


def _warn_projection_backlog(sessions):
    status = projection_status(sessions)
    if status["pending_count"] >= 1000 or status["oldest_pending_seconds"] >= 300:
        logger.warning(
            "库存投影积压告警：pending_count=%s oldest_pending_seconds=%s",
            status["pending_count"],
            status["oldest_pending_seconds"],
        )
    if status["dead_letter_count"]:
        logger.warning("库存投影死信告警：dead_letter_count=%s", status["dead_letter_count"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--bootstrap", type=UUID, help="显式为该原工作簿初始化/补缺投影，不覆盖草稿"
    )
    action.add_argument("--once", action="store_true", help="同步至多一行并刷新库存投影")
    action.add_argument("--status", action="store_true", help="只读取核心库的积压、滞后与死信数量")
    action.add_argument(
        "--republish",
        action="store_true",
        help="显式重新入队全量PN、已登记原行及死信；不bootstrap新档案，不删除审计",
    )
    action.add_argument(
        "--grant-editor", metavar="ROLE", help="显式重设已初始化投影的列权限；仅允许原始cNN列编辑"
    )
    parser.add_argument("--batch-size", type=int, default=250, help="重发布每批1至1000个实体")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 1000:
        parser.error("batch-size必须在1至1000之间")
    settings = get_settings()
    if not args.status and (
        not settings.nocodb_projection_database_url.get_secret_value()
        or (args.grant_editor is None and not settings.nocodb_bridge_actor_id)
    ):
        parser.error("必须配置独立投影 owner DSN 和自动同步服务账号")
    logging.basicConfig(level=settings.log_level)
    database = Database(settings)
    if args.status:
        try:
            print(json.dumps(projection_status(database.sessions), ensure_ascii=False))
        except SQLAlchemyError:
            logger.error("库存投影状态暂不可用，请核对核心数据库连接和迁移版本")
            raise SystemExit(1) from None
        finally:
            database.dispose()
        return
    projection = projection_engine(
        settings.nocodb_projection_database_url.get_secret_value(),
        settings.database_url.get_secret_value(),
    )
    shop_origin = str(settings.nocodb_shop_origin or "").rstrip("/")
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    try:
        if args.republish:
            try:
                result = republish_projection(
                    database.sessions, settings.nocodb_bridge_actor_id, batch_size=args.batch_size
                )
            except (HTTPException, SQLAlchemyError, ValueError):
                logger.error("全量重发布未完成；已入队批次保留，可在核对服务账号和数据库后重试")
                raise SystemExit(1) from None
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.grant_editor is not None:
            try:
                result = grant_mapped_editor(database.sessions, projection, args.grant_editor)
            except (SQLAlchemyError, ValueError):
                # 数据库异常可能包含原始列名、SQL参数或连接信息，不输出异常正文。
                logger.error("投影编辑授权未完成，事务已回滚；请核对独立角色及投影初始化状态")
                raise SystemExit(1) from None
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.bootstrap:
            result = bootstrap(
                database.sessions, projection, args.bootstrap, settings.nocodb_bridge_actor_id
            )
            print(json.dumps({"sheets": result}, ensure_ascii=False))
            return
        next_status_at = 0
        while not stopping.is_set():
            if monotonic() >= next_status_at:
                try:
                    _warn_projection_backlog(database.sessions)
                except Exception as error:
                    logger.warning("库存投影状态检查暂缓，异常类别=%s", type(error).__name__)
                next_status_at = monotonic() + 60
            projected = 0
            try:
                projected = refresh_projection(
                    database.sessions, projection, shop_origin=shop_origin
                )
            except SQLAlchemyError:
                logger.warning("库存投影暂时无法访问数据库；待投影事件保留")
            except Exception as error:
                logger.warning("库存投影暂缓，异常类别=%s", type(error).__name__)
            worked = bool(projected)
            try:
                worked = (
                    sync_one(
                        database.sessions,
                        projection,
                        settings.nocodb_bridge_actor_id,
                        settle_seconds=2,
                    )
                    or worked
                )
            except SQLAlchemyError:
                # 只记录固定分类；SQL参数可能包含原始人员/合同，不记录异常正文。
                logger.warning("表格同步暂时无法访问数据库；当前草稿及已同步库存保留")
            except Exception as error:
                logger.warning("表格同步暂缓，异常类别=%s", type(error).__name__)
            if args.once:
                return
            if not worked:
                stopping.wait(settings.nocodb_bridge_poll_seconds)
    finally:
        projection.dispose()
        database.dispose()


if __name__ == "__main__":
    main()
