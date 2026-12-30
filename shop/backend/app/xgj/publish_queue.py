"""官方挂牌发件箱。每次持租写入复核原到期时刻，远端操作前先记阶段。"""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import sessionmaker

from app.cycle_sell_models import CycleSellListing
from app.models import now_utc
from app.xgj.listing_offer import queue_sold_out
from app.xgj.publish_receipts import ReceiptState, classify, write_pending
from app.xianguanjia_models import XgjPublishJob

ROUTE = "xgj_open_api"
POLL_SECONDS = 10
LEASE_SECONDS = 120
MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)


class JobError(RuntimeError):
    """发布前置条件未满足。"""


class LeaseLost(RuntimeError):
    """领取已失效，新的 worker 持有该任务。"""


@dataclass(frozen=True)
class Job:
    id: UUID
    listing_id: UUID
    action: str
    request: dict
    result: dict
    lease_until: datetime


def claim(sessions: sessionmaker) -> Job | None:
    with sessions.begin() as session:
        now = now_utc()
        row = session.scalar(
            select(XgjPublishJob)
            .where(
                XgjPublishJob.request["route"].astext == ROUTE,
                XgjPublishJob.available_at <= now,
                or_(
                    XgjPublishJob.status == "queued",
                    and_(
                        XgjPublishJob.status == "running",
                        or_(
                            XgjPublishJob.locked_until <= now,
                            XgjPublishJob.locked_until.is_(None),
                        ),
                    ),
                ),
            )
            .order_by(XgjPublishJob.available_at, XgjPublishJob.created_at, XgjPublishJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return None
        if _isolate_receipt(row):
            return None
        # 旧版 record_step(wait=True) 也将两者设为同一时刻。正常回读有独立轮询上限。
        polling = (
            row.status == "running"
            and row.locked_until == row.available_at
            and ("polls" in row.result or "content_polls" in row.result)
        )
        if not polling:
            if row.attempts >= MAX_ATTEMPTS:
                _quarantine(row, "任务多次中断，请核对平台回执")
                return None
            row.attempts += 1
        row.status = "running"
        row.locked_until = now + timedelta(seconds=LEASE_SECONDS)
        return Job(
            row.id,
            row.listing_id,
            row.action,
            dict(row.request),
            dict(row.result),
            row.locked_until,
        )


def owned_row(session, job: Job) -> XgjPublishJob:
    row = session.get(XgjPublishJob, job.id, with_for_update=True)
    if (
        row is None
        or row.status != "running"
        or row.locked_until != job.lease_until
        or row.locked_until <= now_utc()
    ):
        raise LeaseLost
    return row


def _isolate_receipt(row: XgjPublishJob) -> bool:
    state = classify(row)
    if state is ReceiptState.NORMAL:
        return False
    error = "缺少可安全恢复的任务阶段，请核对原始回执"
    if state is ReceiptState.DAMAGED:
        # 原回执与当时的任务状态可能互相矛盾。改写状态前固化损坏判定和原文，
        # 保留顶层商品号与阶段供既有只读查询使用，禁止转成可由普通核对解除的任务。
        raw = row.result
        if not isinstance(raw, dict):
            error = "任务结果格式异常，请核对原始回执"
        fields = raw if isinstance(raw, dict) else {}
        row.result = {**fields, "invalid_result": raw}
    _quarantine(row, error, review=True)
    return True


@contextmanager
def _lease(sessions: sessionmaker, job: Job):
    """领取后重新检查数据库中的回执。先提交隔离，再终止后续远端操作。"""
    with sessions.begin() as session:
        row = owned_row(session, job)
        if not _isolate_receipt(row):
            yield session, row
            return
    raise LeaseLost


def _quarantine(row: XgjPublishJob, error: str, *, review: bool = False) -> None:
    needs_review = review or write_pending(row)
    row.status = "failed"
    row.error = error
    row.finished_at = row.updated_at = now_utc()
    row.locked_until = None
    row.result = {
        **row.result,
        "dead_letter": True,
        "needs_review": needs_review,
    }
    logger.error("挂牌任务 %s 已隔离，累计领取 %d 次", row.id, row.attempts)


def defer_failure(sessions: sessionmaker, job: Job) -> None:
    """仅修改当前持有的租约。按数据库的最新阶段恢复，保留远端未决证据。"""
    with _lease(sessions, job) as (_, row):
        if row.result.get("phase") == "creating":
            # 可能已创建，无安全重试步骤。直接冻结，维持原任务已选图片的抓取资格。
            _quarantine(row, "创建结果未知，请按商家编码核对闲管家后台")
            return
        if row.attempts >= MAX_ATTEMPTS:
            _quarantine(row, "任务异常达到重试上限，请核对平台回执")
            return
        row.available_at = now_utc() + timedelta(seconds=min(60, 5 * 2**row.attempts))
        row.locked_until = None
        row.status = "queued"


def record_step(sessions: sessionmaker, job: Job, result: dict, *, wait: bool = False) -> None:
    with _lease(sessions, job) as (_, row):
        row.result = result
        if not _isolate_receipt(row):
            if wait:
                row.available_at = now_utc() + timedelta(seconds=POLL_SECONDS)
                row.locked_until = row.available_at
            return
    # 在事务外终止后续操作，保留已提交的隔离证据。
    raise LeaseLost


def record_draft(sessions: sessionmaker, job: Job, product_id: int) -> None:
    with _lease(sessions, job) as (session, row):
        row.result = {"phase": "ready_to_publish", "external_listing_id": str(product_id)}
        listing = session.get(CycleSellListing, job.listing_id, with_for_update=True)
        listing.external_listing_id = str(product_id)
        listing.publish_status = "draft"
        listing.publish_detail = {
            **listing.publish_detail,
            "route": ROUTE,
            "request": job.request,
        }
        listing.updated_at = now_utc()


def finish(
    sessions: sessionmaker,
    job: Job,
    *,
    error: str | None = None,
    needs_review: bool | None = None,
    product_id: int | None = None,
    item_id: str | None = None,
    confirmed_quantity: int | None = None,
    stock_cap: int | None = None,
) -> None:
    with _lease(sessions, job) as (session, row):
        if needs_review is None:
            needs_review = write_pending(row)
        row.status = "failed" if error else "done"
        row.error = error
        row.locked_until = None
        row.finished_at = now_utc()
        row.updated_at = row.finished_at
        row.result = {**row.result, "needs_review": needs_review}
        if error:
            return
        listing = session.get(CycleSellListing, job.listing_id, with_for_update=True)
        apply_receipt(listing, row, product_id, item_id, confirmed_quantity)
        if row.request.get("mode") == "description":
            return
        detail = listing.publish_detail
        if stock_cap is not None and (stock_cap == 0 or stock_cap < detail["request"]["qty"]):
            # 发布到回读之间库存可能再次下降，与完成回执同事务补偿。
            session.flush()
            queue_sold_out(session, listing.sku_id, job.request["shop"], stock_cap)


def apply_receipt(
    listing: CycleSellListing,
    row: XgjPublishJob,
    product_id: int,
    item_id: str | None,
    confirmed_quantity: int | None,
) -> None:
    """同事务内写原挂牌和任务回执。人工核对也沿用这份快照规则。"""
    if row.action == "delist" and item_id is None:
        item_id = listing.publish_detail.get("result", {}).get("item_id")
    row.result = {"external_listing_id": str(product_id), "item_id": item_id}
    if row.request.get("mode") == "description":
        detail = listing.publish_detail
        snapshot = {**detail["request"], "content": row.request["content"]}
        if "title" in row.request:
            snapshot["title"] = row.request["title"]
        if "image_keys" in row.request:
            snapshot["image_keys"] = row.request["image_keys"]
        listing.publish_detail = {**detail, "request": snapshot}
        listing.updated_at = now_utc()
        return
    listing.publish_status = "offline" if row.action == "delist" else "published"
    listing.external_listing_id = str(product_id)
    detail = {**listing.publish_detail, "route": ROUTE, "result": row.result}
    if row.action == "publish":
        detail["request"] = {
            **detail["request"],
            "qty": row.request["qty"] if confirmed_quantity is None else confirmed_quantity,
            "list_price_cents": row.request["list_price_cents"],
        }
        listing.list_price_cents = row.request["list_price_cents"]
    listing.publish_detail = detail
    listing.updated_at = now_utc()
