"""开放平台 worker 与类目同步入口。"""

import argparse
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.cycle_sell_models import CycleSellListing
from app.db import Database
from app.models import PN, SKU, now_utc
from app.stock_guard import has_warehouse_binding
from app.xgj.listing_description import (
    stored_listing_description,
    validate_listing_description,
    validate_listing_title,
)
from app.xgj.listing_offer import (
    all_sku_gallery_images,
    balances_for_publication,
    legacy_copy_revision,
    listing_offer,
    queue_sold_out,
    relist_image_blocked_by_gallery,
)
from app.xgj.open_api import OpenApi, OpenApiError, OpenApiRejected
from app.xgj.order_inbox import has_shortage
from app.xgj.shops import available_shops, scope, shop_pro_map
from app.xgj.store import _image_url
from app.xianguanjia_models import XgjPublishJob, XianguanjiaCategory

ROUTE = "xgj_open_api"
BUSINESS_FIELDS = {"item_biz_type": 2, "sp_biz_type": 9}
POLL_SECONDS = 10
MAX_POLLS = 18
LEASE_SECONDS = 120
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
                        XgjPublishJob.locked_until <= now,
                    ),
                ),
            )
            .order_by(XgjPublishJob.available_at, XgjPublishJob.created_at, XgjPublishJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return None
        if row.status == "queued":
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


def record_step(sessions: sessionmaker, job: Job, result: dict, *, wait: bool = False) -> None:
    with sessions.begin() as session:
        row = owned_row(session, job)
        row.result = result
        if wait:
            row.available_at = now_utc() + timedelta(seconds=POLL_SECONDS)
            row.locked_until = row.available_at


def record_draft(sessions: sessionmaker, job: Job, product_id: int) -> None:
    with sessions.begin() as session:
        row = owned_row(session, job)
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
    with sessions.begin() as session:
        row = owned_row(session, job)
        row.status = "failed" if error else "done"
        row.error = error
        row.locked_until = None
        row.finished_at = now_utc()
        row.updated_at = row.finished_at
        if needs_review is None:
            phase = row.result.get("phase", "")
            needs_review = phase == "creating" or phase.startswith("wait_")
        row.result = {**row.result, "needs_review": needs_review}
        if error:
            return
        listing = session.get(CycleSellListing, job.listing_id, with_for_update=True)
        if job.action == "delist" and item_id is None:
            item_id = listing.publish_detail.get("result", {}).get("item_id")
        row.result = {"external_listing_id": str(product_id), "item_id": item_id}
        if job.request.get("mode") == "description":
            detail = listing.publish_detail
            snapshot = {**detail["request"], "content": job.request["content"]}
            if "title" in job.request:
                snapshot["title"] = job.request["title"]
            if "image_keys" in job.request:
                snapshot["image_keys"] = job.request["image_keys"]
            listing.publish_detail = {**detail, "request": snapshot}
            listing.updated_at = now_utc()
            return
        listing.publish_status = "offline" if job.action == "delist" else "published"
        listing.external_listing_id = str(product_id)
        detail = {**listing.publish_detail, "route": ROUTE, "result": row.result}
        if job.action == "publish":
            detail["request"] = {
                **detail["request"],
                "qty": job.request["qty"] if confirmed_quantity is None else confirmed_quantity,
                "list_price_cents": job.request["list_price_cents"],
            }
            listing.list_price_cents = job.request["list_price_cents"]
        listing.publish_detail = detail
        listing.updated_at = now_utc()
        if stock_cap is not None and (stock_cap == 0 or stock_cap < detail["request"]["qty"]):
            # 发布到回读之间库存可能再次下降，与完成回执同事务补偿。
            session.flush()
            queue_sold_out(session, listing.sku_id, job.request["shop"], stock_cap)


def stock_fields(request: dict) -> dict:
    quantity = request.get("qty")
    price = request.get("list_price_cents")
    if type(quantity) is not int or not 1 <= quantity <= 399960:
        raise JobError("挂出数量必须在 1 至 399960 之间")
    if type(price) is not int or price < 1:
        raise JobError("标价必须大于零")
    return {"stock": quantity, "price": price}


def _current_cap(sessions: sessionmaker, settings: Settings, job: Job) -> int | None:
    if not settings.inventree_enabled or not settings.xgj_auto_stock_cap_enabled:
        return None
    sku_id = UUID(job.request["outer_id"])
    with sessions() as session:
        if has_shortage(session, sku_id):
            return 0
        balance = balances_for_publication(session, settings, [sku_id]).get(sku_id)
    return balance.available if balance is not None else None


def check_stock(
    sessions: sessionmaker, settings: Settings, job: Job, quantity: int | None = None
) -> None:
    if quantity is None:
        quantity = stock_fields(job.request)["stock"]
    if settings.inventree_enabled != ("content_revision" in job.request):
        raise JobError("库存来源已切换，请重新确认上架")
    check_cap = settings.xgj_auto_stock_cap_enabled
    with sessions() as session:
        shop_name = job.request.get("shop")
        if shop_name and shop_pro_map(session, settings).get(shop_name) is False and quantity > 1:
            raise JobError("非鱼小铺账号单件商品只能挂 1 件库存")
        balance = None
        if settings.inventree_enabled:
            sku_id = UUID(job.request["outer_id"])
            balance = balances_for_publication(session, settings, [sku_id]).get(sku_id)
            if check_cap and (balance is None or balance.available < quantity):
                raise JobError("可售库存不足或未知，请核对仓库")
        row = session.execute(
            select(SKU, PN, CycleSellListing)
            .select_from(CycleSellListing)
            .join(SKU, SKU.id == CycleSellListing.sku_id)
            .join(PN, PN.id == SKU.pn_id)
            .where(CycleSellListing.id == job.listing_id)
        ).one_or_none()
        if row is None or not row[1].catalog_active or row[1].merged_into_id is not None:
            raise JobError("商品已停用或合并")
        sku, pn, listing = row
        if not settings.inventree_enabled:
            if has_warehouse_binding(session, pn.id):
                raise JobError("已由独立仓接管，请核对仓库配置")
            if check_cap and sku.qty_on_hand < quantity:
                raise JobError("当前商城库存不足，请重新填写挂出数量")
            if job.request.get("mode") == "relist":
                available_keys = {
                    image.oss_key for image in all_sku_gallery_images(session, [sku]).get(sku.id, [])
                }
                if blocked := relist_image_blocked_by_gallery(
                    listing.publish_detail.get("request", {}), available_keys
                ):
                    raise JobError(blocked)
            revision = job.request.get("legacy_content_revision")
            if revision and revision != legacy_copy_revision(pn, sku):
                raise JobError("库存、选图或商品文案已变化，请核对确认后再上架")
            return
        if str(sku.id) != job.request["outer_id"]:
            raise JobError("挂牌对应的 SKU 已变化")
        available_keys = {
            image.oss_key for image in all_sku_gallery_images(session, [sku]).get(sku.id, [])
        }
        offer = listing_offer(
            session,
            pn,
            sku,
            balance,
            job.request["mode"],
            listing.publish_detail.get("request", {}),
            check_stock_cap=check_cap,
            available_keys=available_keys,
        )
        if offer.blocked:
            raise JobError(offer.blocked)
        if offer.revision != job.request["content_revision"]:
            raise JobError("库存、选图、文案或价格已变化，请核对确认后再上架")


def _validated_copy(title: str, description: str) -> tuple[str, str]:
    # 旧任务、进程恢复及远端草稿同样不能绕开对客文案校验。
    try:
        return validate_listing_title(title), validate_listing_description(description)
    except ValueError as exc:
        raise JobError(str(exc)) from None


def create_payload(request: dict, settings: Settings) -> dict:
    images = [
        f"{settings.xgj_open_api_image_base}/{quote(key, safe='/')}"
        for key in request.get("image_keys", [])[:9]
    ]
    leaf = request.get("channel_cat_id")
    if not images or not leaf:
        raise JobError("上架需要类目、标题及图库图片")
    title, content = _validated_copy(request.get("title"), stored_listing_description(request))
    return {
        **BUSINESS_FIELDS,
        **stock_fields(request),
        "channel_cat_id": leaf,
        "outer_id": request["outer_id"],
        "express_fee": settings.xgj_open_api_express_fee_cents,
        "publish_shop": [
            {
                "images": images,
                "user_name": settings.xgj_open_api_shop,
                "province": settings.xgj_open_api_province,
                "city": settings.xgj_open_api_city,
                "district": settings.xgj_open_api_district,
                "title": title,
                "content": content,
            }
        ],
    }


def read_detail(api: OpenApi, job: Job, product_id: int) -> tuple[dict, dict]:
    details = api.post("product/detail", {"product_id": product_id})
    if not isinstance(details, dict):
        raise OpenApiError("开放平台未返回商品详情")
    if str(details.get("product_id")) != str(product_id):
        raise OpenApiError("开放平台商品详情与请求不一致")
    shops = details.get("publish_shop")
    if details.get("outer_id") != job.request.get("outer_id") or not isinstance(shops, list):
        raise JobError("远端商品编码无法关联到本地 SKU")
    owned_shops = [shop for shop in shops if isinstance(shop, dict)]
    if len(owned_shops) != 1 or owned_shops[0].get("user_name") != job.request["shop"]:
        raise JobError("远端商品未关联到当前店铺或涉及多个店铺")
    return details, owned_shops[0]


def fields_match(details: dict, fields: dict) -> bool:
    return all(str(details.get(key)) == str(value) for key, value in fields.items())


def stock_matches(details: dict, job: Job) -> bool:
    return fields_match(details, stock_fields(job.request))


def provider_quantity(details: dict) -> int | None:
    quantity = details.get("stock")
    return quantity if type(quantity) is int and quantity >= 0 else None


def listing_is_live(details: dict, shop: dict | None) -> bool:
    return (
        details.get("product_status") == 22
        and (shop or {}).get("status") == 1
        and shop_item_id(shop) is not None
    )


def description_state_matches(details: dict, shop: dict, job: Job) -> bool:
    if len(details["publish_shop"]) != 1:
        return False
    status = job.request.get("listing_status")
    if status == "published":
        return listing_is_live(details, shop)
    expected = {"draft": 21, "offline": 31}.get(status)
    return expected is not None and details.get("product_status") == expected


def created_content(job: Job) -> str | None:
    if job.request.get("mode") in {"create", "relist"} or job.request.get(
        "require_content_readback"
    ):
        return stored_listing_description(job.request)
    return None


def description_shop_fields(shop: dict, content: str) -> dict:
    """Build an edit from the matched shop's current writable fields."""
    images = shop.get("images")
    urls = list(map(_image_url, images)) if isinstance(images, list) else []
    title = shop.get("title")
    locations = {key: shop.get(key) for key in ("province", "city", "district")}
    if (
        not 1 <= len(urls) <= 30
        or None in urls
        or len(set(urls)) != len(urls)
        or not isinstance(title, str)
        or not title.strip()
        or any(type(value) is not int or value <= 0 for value in locations.values())
    ):
        raise JobError("无法确认挂牌原图、标题或完整发货地，请先核对闲管家后台")
    fields = {
        "user_name": shop["user_name"],
        "images": urls,
        "title": title,
        **locations,
        "content": content,
    }
    white_image = shop.get("white_images")
    if white_image is not None and white_image != "":
        url = _image_url(white_image)
        if url is None:
            raise JobError("无法确认挂牌白底图，请先核对闲管家后台")
        fields["white_images"] = url
    for key, value_type in (
        ("service_support", str),
        ("express_way", int),
        ("is_self_pickup", bool),
    ):
        value = shop.get(key)
        if value is not None:
            if type(value) is not value_type:
                raise JobError("无法确认挂牌服务或物流设置，请先核对闲管家后台")
            fields[key] = value
    return fields


def update_fields(sessions: sessionmaker, settings: Settings, job: Job, details: dict) -> dict:
    desired = stock_fields(job.request)
    with sessions() as session:
        listing = session.get(CycleSellListing, job.listing_id)
        previous = listing.publish_detail.get("request", {}) if listing else {}
    prior_quantity = previous.get("qty")
    remote_quantity = provider_quantity(details)
    if type(prior_quantity) is not int or remote_quantity is None:
        raise JobError("无法核实已挂牌数量，请核对闲管家后台")
    if settings.inventree_enabled and settings.xgj_auto_stock_cap_enabled and not fields_match(
        details, {"price": previous.get("list_price_cents")}
    ):
        raise JobError("闲鱼当前售价已变化，请先核对闲管家后台")
    if desired["stock"] == prior_quantity:
        # 仅改价时不把本地快照里的旧数量写回，保留闲鱼已售后的余量。
        check_stock(sessions, settings, job, remote_quantity)
        return {"price": desired["price"]}
    if settings.xgj_auto_stock_cap_enabled and remote_quantity != prior_quantity:
        raise JobError("闲鱼剩余数量已变化，请先核对闲管家后台")
    if desired["price"] == previous.get("list_price_cents") and not fields_match(
        details, {"price": desired["price"]}
    ):
        raise JobError("闲鱼当前售价已变化，请先核对闲管家后台")
    check_stock(sessions, settings, job)
    return desired


def begin_remote_write(
    sessions: sessionmaker,
    api: OpenApi,
    job: Job,
    phase: str,
    endpoint: str,
    product_id: int,
    extra: dict[str, Any],
    *,
    previous_images: list[str] | None = None,
) -> None:
    result = {"phase": phase, "external_listing_id": str(product_id), "polls": 0}
    if phase == "wait_update":
        result["expected"] = extra
    if phase == "wait_description" and previous_images is not None:
        result["previous_images"] = previous_images
    record_step(sessions, job, result)
    try:
        api.post(endpoint, {"product_id": product_id, **extra})
    except OpenApiRejected as exc:
        finish(sessions, job, error=str(exc), needs_review=False)
        return
    except OpenApiError:
        # 远端可能已接受写入。接下来只读回查。
        pass
    record_step(sessions, job, result, wait=True)


def wait_for_created_content(sessions: sessionmaker, job: Job, product_id: int) -> None:
    polls = job.result.get("content_polls", 0) + 1
    if polls >= MAX_POLLS:
        finish(
            sessions,
            job,
            error="无法确认挂牌的标题或商品简介，请核对闲管家后台",
            needs_review=True,
        )
        return
    record_step(
        sessions,
        job,
        {
            "phase": "ready_to_publish",
            "external_listing_id": str(product_id),
            "content_polls": polls,
        },
        wait=True,
    )


def publish(
    sessions: sessionmaker, api: OpenApi, settings: Settings, job: Job, product_id: int
) -> None:
    _validated_copy(job.request.get("title"), stored_listing_description(job.request))
    expected_content = created_content(job)
    require_title = job.request.get("require_title_readback")
    require_content = require_title or job.request.get("require_content_readback")
    try:
        details, shop = read_detail(api, job, product_id)
    except OpenApiError:
        if not require_content:
            raise
        wait_for_created_content(sessions, job, product_id)
        return
    except JobError as exc:
        if not require_content:
            raise
        finish(sessions, job, error=str(exc), needs_review=True)
        return
    reported_content = shop.get("content")
    if "title" in shop and shop["title"] != job.request["title"]:
        finish(
            sessions,
            job,
            error="远端商品标题与待上架设置不一致，请核对闲管家后台",
            needs_review=True,
        )
        return
    if (
        expected_content is not None
        and isinstance(reported_content, str)
        and reported_content != expected_content
    ):
        finish(
            sessions,
            job,
            error="远端商品简介与待上架设置不一致，请核对闲管家后台",
            needs_review=True,
        )
        return
    if (require_content and not isinstance(reported_content, str)) or (
        require_title and "title" not in shop
    ):
        wait_for_created_content(sessions, job, product_id)
        return
    if details.get("product_status") not in {21, 31}:
        raise JobError("远端商品当前不可重新上架，请核对闲管家后台")
    if not stock_matches(details, job):
        raise JobError("远端库存或标价与待上架设置不一致")
    check_stock(sessions, settings, job)
    begin_remote_write(
        sessions,
        api,
        job,
        "wait_publish",
        "product/publish",
        product_id,
        {"user_name": [job.request["shop"]]},
    )


def reconcile(
    sessions: sessionmaker, api: OpenApi, settings: Settings, job: Job, phase: str
) -> None:
    product_id = int(job.result["external_listing_id"])
    details = shop = None
    try:
        details, shop = read_detail(api, job, product_id)
    except OpenApiError:
        pass
    if details is not None:
        status = details.get("product_status")
        if phase == "wait_relist_edit" and status in {21, 31} and stock_matches(details, job):
            # 库存写入已验证，才允许发起一次上架。崩溃恢复也经过此前置点。
            record_step(
                sessions, job, {"phase": "ready_to_publish", "external_listing_id": str(product_id)}
            )
            publish(sessions, api, settings, job, product_id)
            return
        if phase == "wait_delist" and status in {23, 31, 33, 36}:
            finish(sessions, job, product_id=product_id, item_id=shop_item_id(shop))
            return
        if phase == "wait_description" and description_state_matches(details, shop, job):
            copy_ok = shop.get("content") == job.request["content"] and (
                "previous_title" not in job.request
                or shop.get("title") == job.request.get("title", job.request["previous_title"])
            )
            images_ok = True
            if "image_keys" in job.request:
                raw_imgs = shop.get("images")
                urls = [_image_url(u) for u in raw_imgs] if isinstance(raw_imgs, list) else []
                expected_count = len(job.request["image_keys"][:9])
                prev_imgs = job.result.get("previous_images")
                images_ok = (
                    len(urls) == expected_count
                    and None not in urls
                    and len(set(urls)) == len(urls)
                    and (prev_imgs is None or urls != prev_imgs)
                )
            if copy_ok and images_ok:
                finish(sessions, job, product_id=product_id, item_id=shop_item_id(shop))
                return
        if phase in {"wait_publish", "wait_update"} and listing_is_live(details, shop):
            expected = job.result.get("expected", stock_fields(job.request))
            quantity = provider_quantity(details)
            expected_content = created_content(job)
            reported_content = shop.get("content")
            content_matches = (
                expected_content is None
                or reported_content == expected_content
                or (
                    not isinstance(reported_content, str)
                    and not job.request.get("require_content_readback")
                    and not job.request.get("require_title_readback")
                )
            )
            if job.request.get("require_title_readback"):
                content_matches = content_matches and shop.get("title") == job.request["title"]
            cap = _current_cap(sessions, settings, job)
            if quantity is not None and content_matches:
                # 发布回读前已成交，价和店铺核对无误且实际已售罄时立即下架。
                sold_out = (
                    cap == 0
                    and "stock" in expected
                    and quantity < expected["stock"]
                    and fields_match(details, {"price": job.request["list_price_cents"]})
                )
                if fields_match(details, expected) or sold_out:
                    finish(
                        sessions,
                        job,
                        product_id=product_id,
                        item_id=shop_item_id(shop),
                        confirmed_quantity=quantity,
                        stock_cap=cap,
                    )
                    return
    polls = job.result.get("polls", 0) + 1
    if polls >= MAX_POLLS:
        finish(sessions, job, error="开放平台结果仍未确认，请核对闲管家后台", needs_review=True)
        return
    record_step(sessions, job, {**job.result, "polls": polls}, wait=True)


def shop_item_id(shop: dict | None) -> str | None:
    item_id = (shop or {}).get("item_id")
    return str(item_id) if item_id and str(item_id) != "0" else None


def dispatch(sessions: sessionmaker, api: OpenApi, settings: Settings, job: Job) -> None:
    phase = job.result.get("phase")
    if phase == "creating":
        finish(sessions, job, error="创建结果未知，请按商家编码核对闲管家后台", needs_review=True)
        return
    shop = job.request.get("shop")
    with sessions() as session:
        names = available_shops(session, settings)
    if not shop or shop not in names:
        raise JobError("任务关联的店铺与当前开放平台配置不一致")
    settings = scope(settings, shop, names[shop])
    if phase == "ready_to_publish":
        publish(sessions, api, settings, job, int(job.result["external_listing_id"]))
        return
    if phase in {
        "wait_delist",
        "wait_publish",
        "wait_update",
        "wait_relist_edit",
        "wait_description",
    }:
        reconcile(sessions, api, settings, job, phase)
        return

    mode = job.request.get("mode")
    if job.action == "publish" and mode == "create":
        check_stock(sessions, settings, job)
        payload = create_payload(job.request, settings)
        record_step(sessions, job, {"phase": "creating"})
        try:
            result = api.post("product/create", payload)
        except OpenApiRejected as exc:
            finish(sessions, job, error=str(exc), needs_review=False)
            return
        except OpenApiError:
            result = None
        identifier = result.get("product_id") if isinstance(result, dict) else None
        if identifier is None or not str(identifier).isdigit() or int(identifier) <= 0:
            finish(
                sessions, job, error="创建结果未知，请按商家编码核对闲管家后台", needs_review=True
            )
            return
        product_id = int(identifier)
        record_draft(sessions, job, product_id)
        publish(sessions, api, settings, job, product_id)
        return

    identifier = str(job.request.get("product_id") or "")
    if not identifier.isdigit() or int(identifier) <= 0:
        raise JobError("任务缺少有效闲管家商品 ID")
    product_id = int(identifier)
    details, shop = read_detail(api, job, product_id)
    status = details.get("product_status")
    if "warehouse_limit" in job.request:
        cap = _current_cap(sessions, settings, job)
        if cap is None or cap != job.request["warehouse_limit"]:
            raise JobError("可售库存已变化或未知，等待下次对账")
        if mode == "reduce":
            if not listing_is_live(details, shop):
                raise JobError("远端商品已不在售，请核对闲管家后台")
            # 只允许缩减，禁止补回已售余量、改价或重新上架。
            with sessions() as session:
                listing = session.get(CycleSellListing, job.listing_id)
                previous = listing.publish_detail.get("request", {})
            remote = provider_quantity(details)
            if remote is None or not fields_match(
                details, {"price": job.request["list_price_cents"]}
            ):
                raise JobError("闲鱼价量已变化或未知，请核对闲管家后台")
            if remote <= cap:
                finish(
                    sessions,
                    job,
                    product_id=product_id,
                    item_id=shop_item_id(shop),
                    confirmed_quantity=remote,
                )
            elif remote != previous.get("qty"):
                raise JobError("闲鱼剩余数量已变化，请核对闲管家后台")
            else:
                begin_remote_write(
                    sessions,
                    api,
                    job,
                    "wait_update",
                    "product/edit/stock",
                    product_id,
                    {"stock": cap},
                )
            return
    if job.action == "delist":
        if status in {23, 31, 33, 36}:
            finish(sessions, job, product_id=product_id, item_id=shop_item_id(shop))
        elif status == 22:
            begin_remote_write(
                sessions, api, job, "wait_delist", "product/downShelf", product_id, {}
            )
        else:
            raise JobError("远端商品当前不在售，请核对闲管家后台")
        return

    if mode == "description":
        if not description_state_matches(details, shop, job):
            raise JobError("远端商品状态或店铺已变化，请核对闲管家后台")
        current_title = shop.get("title")
        title, content = _validated_copy(
            job.request.get("title", job.request.get("previous_title", current_title)),
            job.request["content"],
        )
        previous = shop.get("content")
        changing_images = "image_keys" in job.request
        if not changing_images and previous == content and current_title == title:
            finish(sessions, job, product_id=product_id, item_id=shop_item_id(shop))
            return
        if (
            "title" in job.request or "previous_title" in job.request
        ) and current_title != job.request.get("previous_title"):
            raise JobError("闲管家商品标题已变化或无法确认，请先核对闲管家后台")
        if previous != job.request["previous_content"]:
            raise JobError("闲管家商品简介已变化或无法确认，请先核对闲管家后台")
        previous_images = None
        edit_shop = {**shop, "title": title}
        if changing_images:
            raw_prev = shop.get("images")
            prev_urls = [_image_url(u) for u in raw_prev] if isinstance(raw_prev, list) else []
            if prev_urls and None not in prev_urls:
                previous_images = prev_urls
            edit_shop["images"] = [
                f"{settings.xgj_open_api_image_base}/{quote(key, safe='/')}"
                for key in job.request["image_keys"][:9]
            ]
        begin_remote_write(
            sessions,
            api,
            job,
            "wait_description",
            "product/edit",
            product_id,
            {"publish_shop": [description_shop_fields(edit_shop, content)]},
            previous_images=previous_images,
        )
        return

    if mode == "update" and listing_is_live(details, shop):
        fields = update_fields(sessions, settings, job, details)
        if fields_match(details, fields):
            finish(
                sessions,
                job,
                product_id=product_id,
                item_id=shop_item_id(shop),
                confirmed_quantity=provider_quantity(details),
            )
        else:
            endpoint = "product/edit/stock" if "stock" in fields else "product/edit"
            begin_remote_write(sessions, api, job, "wait_update", endpoint, product_id, fields)
        return
    if mode != "relist" or status not in {21, 31}:
        raise JobError("远端商品状态已变化，请核对闲管家后台")
    check_stock(sessions, settings, job)
    _validated_copy(job.request.get("title"), stored_listing_description(job.request))
    if shop.get("content") != job.request.get("content") or shop.get("title") != job.request.get(
        "title"
    ):
        raise JobError("原挂牌标题或简介已变化，请核对闲管家后台")
    if settings.inventree_enabled:
        with sessions() as session:
            listing = session.get(CycleSellListing, job.listing_id)
            saved = listing.publish_detail.get("request", {})
        # 售罄挂牌的原剩余量可以为零，新的挂出数量仍必须是正整数。
        if not stock_matches(details, job) and (
            provider_quantity(details) is None
            or provider_quantity(details) != saved.get("qty")
            or not fields_match(details, {"price": saved.get("list_price_cents")})
        ):
            raise JobError("远端草稿的数量或标价已变化，请核对闲管家后台")
    if stock_matches(details, job):
        publish(sessions, api, settings, job, product_id)
        return
    begin_remote_write(
        sessions,
        api,
        job,
        "wait_relist_edit",
        "product/edit/stock",
        product_id,
        stock_fields(job.request),
    )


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
        logger.info("任务 %s 的领取已失效", job.id)
    return job.id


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
    database = Database(settings)
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            api = OpenApi(client, settings)
            if args.sync_categories:
                logger.info("同步闲鱼类目 %d 条", sync_categories(database.sessions, api))
                return 0
            while True:
                job_id = process_one(database.sessions, api, settings)
                if args.once:
                    return 0
                if job_id is None:
                    time.sleep(settings.xgj_worker_poll_seconds)
    except OpenApiError as exc:
        logger.error("%s", exc)
        return 1
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
