"""仅对已失败的官方任务核对原店回执。平台只读，人工结论和原任务一起提交。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cycle_sell_models import CycleSellListing as Listing
from app.models import SKU, AuditLog, User, now_utc
from app.services.alias_guard import lock_writable_pns
from app.xgj.listing_state import latest_job, listing_revision
from app.xgj.publish_confirmation import description_confirmed
from app.xgj.publish_fields import (
    created_content,
    fields_match,
    listing_is_live,
    provider_quantity,
    read_detail,
    shop_item_id,
    stock_fields,
)
from app.xgj.publish_queue import ROUTE, JobError, apply_receipt
from app.xgj.publish_receipts import ReceiptState, classify
from app.xgj.shops import available_shops
from app.xianguanjia_models import XianguanjiaAuthorization as Shop


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    shop: str = Field(min_length=1, max_length=128)
    job_id: UUID
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    outcome: Literal["verify", "not_created"]
    product_id: str | None = Field(default=None, pattern="^[1-9][0-9]{0,19}$")
    reason: str = Field(min_length=1, max_length=300, pattern=r"^[^\x00]+$")

    @model_validator(mode="after")
    def check_product(self):
        if (self.outcome == "verify") != (self.product_id is not None):
            raise ValueError("核对商品须提供商品号，确认未创建时请留空")
        return self


@dataclass(frozen=True)
class Receipt:
    status: str
    item_id: str | None = None
    quantity: int | None = None


def _target(session, settings, sku_id, payload, *, lock_action=None):
    lock = lock_action is not None
    shop_query = select(Shop).where(Shop.shop_login == payload.shop)
    if lock:
        sku = session.get(SKU, sku_id)
        if sku is None:
            raise JobError("库存商品不存在")
        pn = lock_writable_pns(session, [sku.pn_id], allow_inactive=lock_action == "delist")[0]
        sku = session.get(SKU, sku_id, with_for_update=True, populate_existing=True)
        if sku is None or sku.pn_id != pn.id:
            raise JobError("库存归属已变化")
        shop_query = shop_query.with_for_update()
    auth = session.scalar(shop_query)
    if payload.shop not in available_shops(session, settings):
        raise JobError("原店铺未启用或授权已过期")
    identity = (auth.authorize_id, auth.identity_digest) if auth else None
    query = select(Listing).where(
        Listing.sku_id == sku_id, Listing.shop_login == payload.shop, Listing.part_id.is_(None)
    )
    listing = session.scalar(query.with_for_update() if lock else query)
    if listing is None or (lock and listing.pn_id != sku.pn_id):
        raise JobError("原挂牌不存在或归属已变化")
    query = latest_job(listing.id)
    job = session.scalar(query.with_for_update() if lock else query)
    if (
        job is None
        or job.id != payload.job_id
        or (lock and job.action != lock_action)
        or job.status != "failed"
        or job.request.get("route") != ROUTE
        or job.request.get("shop") != payload.shop
        or job.request.get("outer_id") != str(sku_id)
        or listing_revision(listing, job) != payload.expected_revision
    ):
        raise JobError("待核对任务已变化，请刷新后重新核对")
    state = classify(job)
    if state is ReceiptState.DAMAGED:
        if not (
            listing.external_listing_id
            or job.request.get("product_id")
            or (isinstance(job.result, dict) and job.result.get("external_listing_id"))
        ):
            raise JobError("缺少原商品号，无法确认远端结果")
        raise JobError("任务回执损坏或阶段不完整，请保留证据并交接核查")
    if state is not ReceiptState.REVIEW:
        raise JobError("待核对任务已变化，请刷新后重新核对")
    identifiers = {
        str(value)
        for value in (
            listing.external_listing_id,
            job.request.get("product_id"),
            job.result.get("external_listing_id"),
        )
        if value is not None
    }
    if identifiers:
        if identifiers != {payload.product_id}:
            raise JobError("只能核对原商品，不能改绑或确认未创建")
    elif not (
        job.action == "publish"
        and job.request.get("mode") == "create"
        and job.result.get("phase") == "creating"
        and listing.publish_status == "held"
    ):
        raise JobError("缺少原商品号，无法确认远端结果")
    return listing, job, identity


def _observe(api, job, product_id: str) -> Receipt:
    details, shop = read_detail(api, job.request, int(product_id))
    if len(details["publish_shop"]) != 1:
        raise JobError("远端店铺归属不唯一")
    status = details.get("product_status")
    item_id = shop_item_id(shop)
    if job.action == "delist":
        if status not in {23, 31, 33, 36}:
            raise JobError("远端尚未确认下架")
        return Receipt("offline", item_id)
    if job.request.get("mode") == "description":
        if not description_confirmed(details, shop, job):
            raise JobError("尚未确认远端图文编辑结果")
        return Receipt("description", item_id)

    expected = job.result.get("expected", stock_fields(job.request))
    quantity = provider_quantity(details)
    if (
        quantity is None
        or not fields_match(details, expected)
        or not fields_match(details, {"price": job.request["list_price_cents"]})
    ):
        raise JobError("远端商品价量与原任务不一致")
    if job.request.get("mode") in {"create", "relist"}:
        if (
            not job.request.get("title")
            or not created_content(job)
            or shop.get("title") != job.request["title"]
            or shop.get("content") != created_content(job)
        ):
            raise JobError("远端标题或简介与原任务不一致")
        if status in {21, 31}:
            return Receipt("draft" if status == 21 else "offline", item_id, quantity)
    if not listing_is_live(details, shop):
        raise JobError("远端尚未确认在售")
    return Receipt("published", item_id, quantity)


def _apply(listing, job, payload, receipt):
    if receipt.status == "not_created":
        job.error = "管理员已核实平台未创建，可重新确认上架"
        return
    if not listing.external_listing_id:
        listing.external_listing_id = payload.product_id
        listing.publish_detail = {
            **listing.publish_detail,
            "route": ROUTE,
            "shop": payload.shop,
            "request": job.request,
        }
    if receipt.status in {"draft", "offline"} and job.action == "publish":
        # 重新上架前的价量修改可能已经生效。保留上一次确认过的图文和类目。
        snapshot = listing.publish_detail.get("request")
        if not isinstance(snapshot, dict):
            raise JobError("原挂牌快照不完整，请核对")
        listing.list_price_cents = job.request["list_price_cents"]
        listing.publish_detail = {
            **listing.publish_detail,
            "request": {
                **snapshot,
                "qty": receipt.quantity,
                "list_price_cents": listing.list_price_cents,
            },
        }
        listing.publish_status = receipt.status
        job.error = "管理员已核实商品仍未在售，可使用原商品重新确认上架"
        job.result = {**job.result, "external_listing_id": payload.product_id}
        return
    apply_receipt(listing, job, int(payload.product_id), receipt.item_id, receipt.quantity)
    job.status = "done"
    job.error = None


def review(
    sessions,
    api,
    settings,
    sku_id: UUID,
    payload: ReviewInput,
    actor: UUID,
    *,
    recheck_session: Callable[[Session], None],
) -> dict:
    with sessions() as session:
        _, original, identity = _target(session, settings, sku_id, payload)

    # 平台请求期间不持有业务锁。按原任务、挂牌版本和店铺身份再次校验。
    receipt = Receipt("not_created")
    if payload.product_id:
        receipt = _observe(api, original, payload.product_id)
    with sessions.begin() as session:
        user = session.get(User, actor, with_for_update=True)
        if user is None or not user.active or user.role != "admin":
            raise JobError("管理员权限已变更")
        listing, job, current_identity = _target(
            session, settings, sku_id, payload, lock_action=original.action
        )
        if identity != current_identity or (job.request, job.result) != (
            original.request,
            original.result,
        ):
            raise JobError("任务或店铺身份已变化，请重新核对")
        # 等待业务锁期间也可能退出或改密。拿齐锁后、写核对结论前再验发起会话。
        recheck_session(session)
        previous = job.result
        detail = {
            "shop": payload.shop,
            "listing_id": str(listing.id),
            "sku_id": str(sku_id),
            "product_id": payload.product_id,
            "item_id": receipt.item_id,
            "outcome": receipt.status,
            "reason": payload.reason,
            "previous_phase": previous.get("phase"),
            "previous_error": job.error,
        }
        _apply(listing, job, payload, receipt)
        listing.updated_at = job.updated_at = now_utc()
        job.result = {
            **previous,
            **job.result,
            "needs_review": False,
            "review_outcome": receipt.status,
        }
        session.add(
            AuditLog(
                actor_id=actor,
                action="xgj.listing_review",
                entity="xgj_publish_job",
                entity_id=job.id,
                detail=detail,
            )
        )
        return {"job_id": job.id, "status": job.status, "outcome": receipt.status}
