"""库存页的挂牌快照、旧版冲突判定和发布模式。"""

from typing import Literal

from sqlalchemy import exists, or_

from app.cycle_sell_models import CycleSellListing
from app.xgj.listing_description import (
    copy_blocked,
    customer_copy_excluded,
    listing_draft,
    relist_copy_blocked,
    standard_listing_copy,
    stored_listing_description,
)
from app.xgj.listing_state import listing_revision
from app.xgj.publish_receipts import requires_review
from app.xianguanjia_models import XgjPublishJob

OPEN_ROUTE = "xgj_open_api"
OPEN_CATEGORY_ID = 0


def _publish_mode(listing: CycleSellListing | None) -> Literal["create", "update", "relist"]:
    if listing is None or not listing.external_listing_id:
        return "create"
    return "update" if listing.publish_status == "published" else "relist"


def _legacy_remote(sku_id):
    return exists().where(
        CycleSellListing.sku_id == sku_id,
        CycleSellListing.part_id.is_not(None),
        or_(
            CycleSellListing.external_listing_id.is_not(None),
            exists().where(
                XgjPublishJob.listing_id == CycleSellListing.id,
                or_(
                    XgjPublishJob.result["external_listing_id"].astext.is_not(None),
                    XgjPublishJob.status == "running",
                    XgjPublishJob.attempts > 0,
                ),
            ),
        ),
    )


def _description(pn, sku):
    for value in (sku.description, pn.summary):
        if value.strip() and not customer_copy_excluded(value):
            return value.strip()
    return ""


def _failed_create_description(job: XgjPublishJob | None, shop: str) -> str | None:
    if not shop or job is None or job.status != "failed" or job.action != "publish":
        return None
    snapshot = job.request
    # 失败时继承用户确认过的简介。自动简介继续从当前商品资料生成。
    if (
        snapshot.get("route") == OPEN_ROUTE
        and snapshot.get("mode") == "create"
        and snapshot.get("shop") == shop
        and snapshot.get("require_content_readback") is True
    ):
        content = stored_listing_description(snapshot)
        if content and not customer_copy_excluded(content):
            return content
    return None


def _inventory_item(sku, pn, listing, job, is_legacy, mapped_category):
    status = "unlisted"
    error = None
    snapshot = {}
    if listing is not None:
        snapshot = listing.publish_detail.get("request", {})
        status = {"published": "published", "offline": "offline"}.get(
            listing.publish_status, "unlisted"
        )
        review = job is not None and requires_review(job)
        if job is not None and (job.status != "done" or review):
            if review:
                status = "needs_review"
            elif job.status != "failed" or status != "published":
                status = job.status
            error = job.error
            if (
                job.action == "publish"
                and status != "published"
                and job.request.get("mode") != "description"
            ):
                snapshot = job.request
    if is_legacy:
        if status not in ("published", "queued", "running", "needs_review"):
            status = "legacy"
        error = error or "存在旧版挂牌或发布记录，请先核对旧店铺挂牌"
    mode = _publish_mode(listing)
    standard = standard_listing_copy(pn)
    draft = listing_draft(pn, sku, standard)
    blocked = copy_blocked(draft) if mode in {"create", "relist"} else None
    if mode == "relist":
        blocked = blocked or relist_copy_blocked(snapshot)
    listing_description = (
        _failed_create_description(
            job, listing.shop_login or listing.publish_detail.get("shop", "")
        )
        if listing is not None and mode == "create" and status == "failed"
        else stored_listing_description(snapshot)
    )
    return {
        "sku_id": sku.id,
        "pn_id": pn.id,
        "pn": pn.pn_display,
        "quality": sku.grade,
        "description": _description(pn, sku),
        "suggested_title": standard.title,
        "suggested_description": standard.description,
        "title": draft.title if mode == "create" else snapshot.get("title"),
        "listing_description": listing_description
        or (draft.description if mode == "create" else ""),
        "publish_blocked": blocked,
        "stock": sku.qty_on_hand,
        "category_id": snapshot.get("channel_cat_id") or mapped_category,
        "listing_id": listing.id if listing else None,
        "review_job_id": job.id if status == "needs_review" else None,
        "publish_mode": mode,
        "listing_revision": listing_revision(listing, job),
        "category_locked": bool(listing and listing.external_listing_id),
        "legacy_conflict": is_legacy,
        "state": status,
        "error": error,
        "quantity": snapshot.get("qty"),
        "price": snapshot.get("list_price_cents"),
    }
