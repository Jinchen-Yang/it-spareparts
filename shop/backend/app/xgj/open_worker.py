"""开放平台 worker 与类目同步入口。"""

import argparse
import logging
import signal
from threading import Event
from uuid import UUID

import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db import Database
from app.models import now_utc
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.publish_actions import dispatch
from app.xgj.publish_confirmation import MAX_POLLS as MAX_POLLS
from app.xgj.publish_fields import BUSINESS_FIELDS
from app.xgj.publish_fields import check_stock as check_stock
from app.xgj.publish_fields import create_payload as create_payload
from app.xgj.publish_queue import JobError, LeaseLost, claim, defer_failure, finish
from app.xgj.publish_queue import record_step as record_step
from app.xianguanjia_models import XianguanjiaCategory

logger = logging.getLogger(__name__)


def sync_categories(sessions: sessionmaker, api: OpenApi) -> int:
    started = now_utc()
    result = api.post("product/category/list", BUSINESS_FIELDS)
    rows = result.get("list") if isinstance(result, dict) else result
    if not isinstance(rows, list) or not rows:
        raise OpenApiError("开放平台未返回有效的类目列表")
    categories = {}
    for row in rows:
        leaf = row.get("channel_cat_id") if isinstance(row, dict) else None
        name = row.get("channel_cat_name") if isinstance(row, dict) else None
        if (
            not isinstance(leaf, str)
            or not 0 < len(leaf) <= 64
            or not isinstance(name, str)
            or not 0 < len(name) <= 200
            or not leaf.strip()
            or not name.strip()
            or "\x00" in name + leaf
            or (leaf in categories and categories[leaf]["name"] != name)
        ):
            raise OpenApiError("开放平台类目结构有误")
        categories[leaf] = {
            "category_id": 0,
            "channel_cat_id": leaf,
            "name": name,
            "raw": row,
            "synced_at": started,
            "active": True,
        }
    statement = insert(XianguanjiaCategory)
    upsert = statement.on_conflict_do_update(
        index_elements=["category_id", "channel_cat_id"],
        set_={
            "name": statement.excluded.name,
            "raw": statement.excluded.raw,
            "synced_at": statement.excluded.synced_at,
            "active": True,
        },
    )
    with sessions.begin() as session:
        if not session.scalar(text("SELECT pg_try_advisory_xact_lock(220041, 2)")):
            raise OpenApiError("已有类目同步任务执行中")
        latest = session.scalar(
            select(func.max(XianguanjiaCategory.synced_at)).where(
                XianguanjiaCategory.category_id == 0
            )
        )
        if latest and latest > started:
            raise OpenApiError("已有更新的类目快照，请刷新")
        session.execute(upsert, list(categories.values()))
        session.execute(
            update(XianguanjiaCategory)
            .where(
                XianguanjiaCategory.category_id == 0,
                XianguanjiaCategory.synced_at < started,
                XianguanjiaCategory.active,
            )
            .values(active=False)
        )
    return len(categories)


def process_one(sessions: sessionmaker, api: OpenApi, settings: Settings) -> UUID | None:
    job = claim(sessions)
    if job is None:
        return None
    try:
        try:
            dispatch(sessions, api, settings, job)
        except (JobError, OpenApiError) as exc:
            finish(sessions, job, error=str(exc))
        except LeaseLost:
            raise
        except Exception as exc:
            logger.error("挂牌任务 %s 异常：%s", job.id, type(exc).__name__)
            defer_failure(sessions, job)
    except LeaseLost:
        logger.info("任务 %s 的领取已失效", job.id)
    return job.id


def run_worker(sessions, api, settings, stopping: Event, *, once: bool) -> int:
    backoff = 1
    while not stopping.is_set():
        try:
            job_id = process_one(sessions, api, settings)
        except Exception as exc:
            # 领取、持久化或连接异常时事务已经回滚，保留既有阶段等待租约到期。
            logger.error("挂牌队列暂不可用：%s", type(exc).__name__)
            if once:
                return 1
            stopping.wait(backoff)
            backoff = min(60, backoff * 2)
            continue
        if once:
            break
        backoff = 1
        if job_id is None:
            stopping.wait(settings.xgj_worker_poll_seconds)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="闲管家开放平台 worker")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--once", action="store_true", help="最多推进一笔任务后退出")
    options.add_argument("--sync-categories", action="store_true", help="同步闲鱼二手商品类目")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if args.sync_categories:
        if not (
            settings.xgj_open_api_read_enabled
            and settings.xgj_open_api_app_key.get_secret_value().strip()
            and settings.xgj_open_api_app_secret.get_secret_value().strip()
        ):
            logger.error("闲管家开放平台只读尚未启用或缺少凭据")
            return 2
    elif not settings.xgj_open_api_ready:
        logger.error("闲管家开放平台写入尚未启用，或缺少凭据、店铺、地区、图片地址、运费配置")
        return 2
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    database = Database(settings)
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            api = OpenApi(client, settings)
            if args.sync_categories:
                logger.info("同步闲鱼类目 %d 条", sync_categories(database.sessions, api))
                return 0
            return run_worker(database.sessions, api, settings, stopping, once=args.once)
    except OpenApiError as exc:
        logger.error("%s", exc)
        return 1
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
