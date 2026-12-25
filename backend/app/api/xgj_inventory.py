"""Administrator inventory and official storefront publication commands."""

import logging
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, exists, func, or_, select

from app.api import xgj_shops
from app.api.xgj_batch import BatchInput, batch_results, submit_batch
from app.auth import AdminDep, SessionDep
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image, now_utc
from app.services.alias_guard import lock_writable_pns
from app.services.gallery import StorageDep
from app.stock_guard import require_legacy
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.xgj.listing_description import (
    copy_blocked,
    customer_copy_excluded,
    listing_draft,
    relist_copy_blocked,
    standard_listing_copy,
    stored_listing_description,
    validate_listing_description,
    validate_listing_title,
)
from app.xgj.listing_offer import (
    balances_for_publication,
    default_gallery,
    gallery_images,
    legacy_copy_revision,
    listing_offer,
    listing_sources,
    preview_image,
    relist_image_blocked,
)
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.open_worker import sync_categories
from app.xgj.recommend import catalog, category_for, sold_prices
from app.xgj.shops import available_shops, scope
from app.xgj.store import StoreListings
from app.xgj_batch_models import XgjListingBatch
from app.xianguanjia_models import PnListingCategory, XgjPublishJob, XianguanjiaCategory

router = APIRouter(prefix="/cycle-sell", tags=["库存上架"])
router.include_router(xgj_shops.router)
OPEN_ROUTE = "xgj_open_api"
OPEN_CATEGORY_ID = 0
ListingDescription = Annotated[str, AfterValidator(validate_listing_description)]


class PublishInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quantity: int = Field(ge=1, le=399960)
    price: int = Field(gt=0, le=100_000_000)
    shop: str | None = Field(default=None, min_length=1, max_length=128)
    category_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[^\x00]+$"
    )
    mode: Literal["create", "update", "relist"]
    expected_revision: str | None = Field(min_length=1, max_length=64)
    description: ListingDescription | None = None
    content_revision: str | None = Field(default=None, min_length=64, max_length=64)

    @model_validator(mode="after")
    def description_only_at_creation(self):
        if self.description is not None and self.mode != "create":
            raise ValueError("请使用商品简介编辑入口修改已建挂牌的简介")
        return self


class DelistInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    shop: str | None = Field(default=None, min_length=1, max_length=128)
    expected_revision: str = Field(min_length=1, max_length=64)


class DescriptionInput(DelistInput):
    description: ListingDescription
    title: Annotated[str, AfterValidator(validate_listing_title)] | None = None


def _publish_mode(listing: CycleSellListing | None) -> Literal["create", "update", "relist"]:
    if listing is None or not listing.external_listing_id:
        return "create"
    return "update" if listing.publish_status == "published" else "relist"


def _listing_revision(listing: CycleSellListing | None, job: XgjPublishJob | None) -> str | None:
    if listing is None:
        return None
    snapshot = (
        str(listing.id),
        listing.publish_status,
        listing.external_listing_id or "",
        listing.updated_at.isoformat(),
        str(job.id) if job is not None else "",
        job.status if job is not None else "",
    )
    return sha256("|".join(snapshot).encode()).hexdigest()


def _check_revision(listing, job, expected_revision):
    if _listing_revision(listing, job) != expected_revision:
        raise HTTPException(409, "挂牌状态已更新，请刷新后重新确认")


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


def _latest_job(listing_id):
    return (
        select(XgjPublishJob)
        .where(XgjPublishJob.listing_id == listing_id)
        .order_by(XgjPublishJob.created_at.desc(), XgjPublishJob.id.desc())
        .limit(1)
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


@router.get("/store-listings")
def store_listings(
    admin: AdminDep,
    request: Request,
    response: Response,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=24, ge=1, le=50),
    shop: str | None = Query(default=None, max_length=128),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        settings = request.app.state.settings
        target = shop or settings.xgj_open_api_shop.strip()
        reader = request.app.state.xgj_store_listings
        if target:
            with request.app.state.database.sessions() as session:
                names = available_shops(session, settings)
            if target not in names:
                raise HTTPException(409, "请先同步并添加该店铺")
            if target != settings.xgj_open_api_shop.strip():
                reader = StoreListings(scope(settings, target, names[target]))
        return reader.page(page, page_size)
    except OpenApiError as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/inventory")
def inventory(
    admin: AdminDep,
    session: SessionDep,
    request: Request,
    response: Response,
    q: str = Query(default="", max_length=256),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=24, ge=1, le=50),
    shop: str | None = Query(default=None, max_length=128),
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    has_inventory = SKU.qty_on_hand > 0
    if settings.inventree_enabled:
        has_inventory = or_(has_inventory, exists().where(WarehouseSku.sku_id == SKU.id))
    legacy = _legacy_remote(SKU.id).correlate(SKU, PN)
    rows_query = (
        select(SKU, PN, CycleSellListing, legacy.label("legacy"))
        .join(PN, PN.id == SKU.pn_id)
        .outerjoin(
            CycleSellListing,
            and_(CycleSellListing.sku_id == SKU.id, CycleSellListing.part_id.is_(None)),
        )
        .where(
            or_(
                and_(PN.catalog_active.is_(True), PN.merged_into_id.is_(None), has_inventory),
                CycleSellListing.id.is_not(None),
                legacy,
            )
        )
    )
    if term := q.strip():
        rows_query = rows_query.where(
            or_(
                PN.pn_display.icontains(term, autoescape=True),
                PN.search_text.icontains(term, autoescape=True),
                SKU.description.icontains(term, autoescape=True),
            )
        )
    total = session.scalar(select(func.count()).select_from(rows_query.subquery()))
    rows = session.execute(
        rows_query.order_by(PN.pn_norm, SKU.grade.desc(), SKU.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    pn_ids = {pn.id for _, pn, _, _ in rows}
    listing_ids = {listing.id for _, _, listing, _ in rows if listing is not None}
    recent_jobs = (
        select(
            XgjPublishJob.id,
            func.row_number()
            .over(
                partition_by=XgjPublishJob.listing_id,
                order_by=(XgjPublishJob.created_at.desc(), XgjPublishJob.id.desc()),
            )
            .label("rank"),
        )
        .where(XgjPublishJob.listing_id.in_(listing_ids))
        .subquery()
    )
    latest_jobs = {
        job.listing_id: job
        for job in session.scalars(
            select(XgjPublishJob)
            .join(recent_jobs, recent_jobs.c.id == XgjPublishJob.id)
            .where(recent_jobs.c.rank == 1)
        )
    }
    categories = XianguanjiaCategory
    mappings = {
        row.pn_id: row.channel_cat_id
        for row in session.scalars(
            select(PnListingCategory)
            .join(categories, categories.channel_cat_id == PnListingCategory.channel_cat_id)
            .where(PnListingCategory.pn_id.in_(pn_ids), categories.category_id == OPEN_CATEGORY_ID)
        )
    }
    sku_ids = [sku.id for sku, _, _, _ in rows]
    names, choices = catalog(session)
    prices = sold_prices(session, sku_ids)
    shops = available_shops(session, settings)
    balances = balances_for_publication(session, settings, sku_ids)
    if settings.inventree_enabled:
        sources = listing_sources(session, [sku for sku, _, _, _ in rows])
    else:
        images_by_sku = default_gallery(session, sku_ids)
        managed_pns = set(
            session.scalars(
                select(WarehouseBinding.pn_id).where(WarehouseBinding.pn_id.in_(pn_ids))
            )
        )
    items = []
    for sku, pn, listing, is_legacy in rows:
        job = latest_jobs.get(listing.id) if listing is not None else None
        item = _inventory_item(sku, pn, listing, job, is_legacy, mappings.get(pn.id))
        if settings.inventree_enabled:
            balance = balances.get(sku.id)
            saved = listing.publish_detail.get("request", {}) if listing else {}
            offer = listing_offer(
                session, pn, sku, balance, item["publish_mode"], saved, source=sources[sku.id]
            )
            item.update(
                title=offer.title if item["publish_mode"] == "create" else saved.get("title"),
                description=offer.description,
                stock_known=balance is not None,
                stock=balance.available if balance is not None else 0,
                on_hand=balance.on_hand if balance is not None else None,
                publish_blocked=offer.blocked,
                content_revision=offer.revision,
                images=[preview_image(image.id) for image in offer.images],
            )
            if item["publish_mode"] != "create":
                item["listing_description"] = stored_listing_description(saved) or ""
            elif (
                job
                and job.request.get("content_revision") == offer.revision
                and not customer_copy_excluded(job.request.get("content") or "")
            ):
                item["listing_description"] = job.request.get("content") or offer.description
            else:
                item["listing_description"] = offer.description
                item["price"] = offer.default_price
        else:
            item["content_revision"] = legacy_copy_revision(pn, sku, preview=True)
            images = images_by_sku.get(sku.id, [])
            item["images"] = [preview_image(image.id) for image in images]
            if item["publish_mode"] == "relist" and not item["publish_blocked"]:
                item["publish_blocked"] = relist_image_blocked(
                    listing.publish_detail.get("request", {}), [image.oss_key for image in images]
                )
            if pn.id in managed_pns:
                item.update(
                    stock=0, stock_known=False, publish_blocked="已由库房接管，请核对库存配置"
                )
        owner = (
            listing.publish_detail.get("shop") if listing else settings.xgj_open_api_shop.strip()
        )
        if not listing and owner not in shops and shops:
            owner = next(iter(shops))
        item.update(shop=owner, shop_locked=listing is not None)
        if owner and owner not in shops:
            item["publish_blocked"] = "所属店铺不可用，请同步授权和 ERP 权益"
        key = item["category_id"]
        source = "locked" if item["category_locked"] else "saved"
        if not item["category_locked"] and key not in names:
            key = category_for(pn, choices)
            source = "rule" if key else "missing"
        item.update(category_id=key, category_name=names.get(key), category_source=source)
        if sku.id in prices:
            item["last_sale_price_cents"] = prices[sku.id]
            if item["publish_mode"] == "relist" and item["state"] == "offline":
                item["previous_price_cents"] = item["price"]
                item["price"] = offer.default_price if settings.inventree_enabled else None
            if item["publish_mode"] != "update" and item["price"] is None:
                item.update(price=prices[sku.id], price_source="last_sale")
        items.append(item)
    return {
        "items": items,
        "total": total,
        "enabled": settings.xgj_open_api_ready,
        "warehouse_enabled": settings.inventree_enabled,
        "shops": [dict(login=key, name=value) for key, value in shops.items()],
    }


def _inventory_item(sku, pn, listing, job, is_legacy, mapped_category):
    status = "unlisted"
    error = None
    snapshot = {}
    if listing is not None:
        snapshot = listing.publish_detail.get("request", {})
        status = {"published": "published", "offline": "offline"}.get(
            listing.publish_status, "unlisted"
        )
        if job is not None and job.status != "done":
            if job.result.get("needs_review"):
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
        _failed_create_description(job, listing.publish_detail.get("shop", ""))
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
        "publish_mode": mode,
        "listing_revision": _listing_revision(listing, job),
        "category_locked": bool(listing and listing.external_listing_id),
        "legacy_conflict": is_legacy,
        "state": status,
        "error": error,
        "quantity": snapshot.get("qty"),
        "price": snapshot.get("list_price_cents"),
    }


@router.get("/inventory/images/{image_id}")
def inventory_image(image_id: UUID, admin: AdminDep, session: SessionDep, storage: StorageDep):
    image = session.get(Image, image_id)
    if image is None or image.status != "gallery" or image.deleted_at is not None:
        raise HTTPException(404, "图库图片不存在")
    key = (
        image.thumb_key if image.thumbnail_status == "ready" and image.thumb_key else image.oss_key
    )
    return RedirectResponse(
        storage.signed_get(key),
        status_code=302,
        headers={
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.api_route("/listing-media/{key:path}", methods=["GET", "HEAD"], include_in_schema=False)
def listing_media(key: str, request: Request, session: SessionDep, storage: StorageDep):
    """闲管家反复抓取同一商品地址，每次只为这次挂牌已选中的图库原图签名。"""
    headers = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}
    missing = HTTPException(404, "商品图片不存在", headers=headers)
    settings = request.app.state.settings
    if not settings.xgj_listing_media_enabled or len(key) > 512 or "\x00" in key:
        raise missing

    shops = available_shops(session, settings)
    if not shops:
        raise missing

    job = XgjPublishJob
    approved = {
        "route": OPEN_ROUTE,
        "mode": "create",
        "image_keys": [key],
    }
    # 创建请求可能在官方返回商品 ID 前触发抓图。明确拒绝的请求不再授权，
    # 回执不明及已取得商品 ID 的任务仍需支持核对、编辑和重新上架。
    remotely_used = or_(
        job.result["external_listing_id"].astext.is_not(None),
        and_(
            job.result["phase"].astext == "creating",
            or_(job.status == "running", job.result.contains({"needs_review": True})),
        ),
    )
    image = session.scalar(
        gallery_images()
        .join(CycleSellListing, CycleSellListing.pn_id == Image.pn_id)
        .join(job, job.listing_id == CycleSellListing.id)
        .where(
            Image.oss_key == key,
            or_(CycleSellListing.condition_bucket == "bad", Image.is_defect.is_(False)),
            job.action == "publish",
            job.publish_way == 1,
            job.confirmed_by.is_not(None),
            job.confirmed_at.is_not(None),
            job.request.contains(approved),
            job.request["shop"].astext.in_(shops),
            job.request["shop"].astext == CycleSellListing.publish_detail["shop"].astext,
            CycleSellListing.publish_detail["route"].astext == OPEN_ROUTE,
            remotely_used,
        )
        .limit(1)
    )
    if image is None:
        raise missing
    if request.method == "HEAD":
        return Response(
            media_type=image.content_type, headers={**headers, "Content-Length": str(image.bytes)}
        )
    return RedirectResponse(
        storage.signed_get(image.oss_key, expires_in=300), status_code=302, headers=headers
    )


@router.get("/categories")
def categories(admin: AdminDep, session: SessionDep, response: Response):
    response.headers["Cache-Control"] = "no-store"
    rows = session.scalars(
        select(XianguanjiaCategory)
        .where(XianguanjiaCategory.category_id == OPEN_CATEGORY_ID, XianguanjiaCategory.active)
        .order_by(XianguanjiaCategory.name, XianguanjiaCategory.channel_cat_id)
    )
    return {"items": [{"id": row.channel_cat_id, "name": row.name} for row in rows]}


@router.post("/categories/sync")
def sync_listing_categories(admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    if not (
        settings.xgj_open_api_read_enabled
        and settings.xgj_open_api_app_key.get_secret_value().strip()
        and settings.xgj_open_api_app_secret.get_secret_value().strip()
    ):
        raise HTTPException(503, "请先配置并启用闲管家读取")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            count = sync_categories(request.app.state.database.sessions, OpenApi(client, settings))
    except OpenApiError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"count": count}


def _locked_listing(session, sku_id, *, publishing):
    sku = session.get(SKU, sku_id)
    if sku is None:
        raise HTTPException(404, "库存商品不存在")
    if publishing:
        pn = lock_writable_pns(session, [sku.pn_id])[0]
    else:
        pn = session.get(PN, sku.pn_id, with_for_update=True)
    sku = session.scalar(
        select(SKU)
        .where(SKU.id == sku_id, SKU.pn_id == pn.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if sku is None:
        raise HTTPException(409, "库存归属已更新，请刷新页面")
    listing = session.scalar(
        select(CycleSellListing)
        .where(CycleSellListing.sku_id == sku_id, CycleSellListing.part_id.is_(None))
        .with_for_update()
    )
    job = session.scalar(_latest_job(listing.id)) if listing is not None else None
    if job is not None and (job.status in ("queued", "running") or job.result.get("needs_review")):
        raise HTTPException(409, "该商品有待处理的任务或待核实的远端结果")
    return sku, pn, listing, job


def _shop(request, session, listing, requested):
    settings = request.app.state.settings
    if not settings.xgj_open_api_ready:
        raise HTTPException(503, "闲管家开放平台尚未启用或配置不完整")
    shop = requested or settings.xgj_open_api_shop.strip()
    if shop and shop not in available_shops(session, settings):
        raise HTTPException(409, "店铺未添加或授权已过期，请先同步店铺")
    if listing is not None and listing.publish_detail.get("shop") != shop:
        raise HTTPException(409, "挂牌所属闲鱼账号与当前配置不一致")
    return shop


@router.post("/inventory/{sku_id}/publish", status_code=202)
def publish_inventory(
    sku_id: UUID, payload: PublishInput, admin: AdminDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        settings = request.app.state.settings
        balance = balances_for_publication(session, settings, [sku_id]).get(sku_id)
        return _queue_publish(session, sku_id, payload, admin.user.id, request, balance)


def _queue_publish(session, sku_id, payload, admin_id, request, balance):
    sku, pn, listing, job = _locked_listing(session, sku_id, publishing=True)
    _check_revision(listing, job, payload.expected_revision)
    mode = payload.mode
    if _publish_mode(listing) != mode:
        raise HTTPException(409, "挂牌操作已变化，请刷新后重新确认")
    shop = _shop(request, session, listing, payload.shop)
    if session.scalar(select(_legacy_remote(sku.id))):
        raise HTTPException(409, "请先核对旧版闲管家挂牌，避免重复上架")
    if "xgj_catalog" not in session.info:
        session.info["xgj_catalog"] = catalog(session)
    names, choices = session.info["xgj_catalog"]
    suggested = category_for(pn, choices)
    saved_category = (
        listing.publish_detail.get("request", {}).get("channel_cat_id") if listing else None
    )
    mapped = session.get(PnListingCategory, pn.id)
    existing = mapped.channel_cat_id if mapped and mapped.category_id == OPEN_CATEGORY_ID else None
    if mode == "create":
        category = payload.category_id or next(
            (key for key in (saved_category, existing) if key in names), suggested
        )
    else:
        category = payload.category_id or saved_category
    if not category or (category not in names and mode != "update"):
        raise HTTPException(422, "未找到可发布类目，请同步闲鱼类目后重试")
    offer = None
    if request.app.state.settings.inventree_enabled:
        saved = listing.publish_detail.get("request", {}) if listing else {}
        offer = listing_offer(session, pn, sku, balance, mode, saved)
        if offer.blocked:
            raise HTTPException(503 if balance is None else 409, offer.blocked)
        if offer.revision != payload.content_revision:
            raise HTTPException(409, "库存、选图、文案或价格已变化，请刷新后重新确认")
        image_keys = offer.keys
    else:
        require_legacy(session, [pn.id])
        if (
            payload.content_revision is not None
            and payload.content_revision != legacy_copy_revision(pn, sku, preview=True)
        ):
            raise HTTPException(409, "库存来源、选图或商品文案已变化，请刷新后重新确认")
        image_query = gallery_images().where(Image.pn_id == pn.id)
        if sku.grade == "good":
            image_query = image_query.where(Image.is_defect.is_(False))
        image_keys = [image.oss_key for image in session.scalars(image_query.limit(9))]
    external_id = listing.external_listing_id if listing else None
    changing_quantity = True
    if external_id:
        saved = listing.publish_detail.get("request", {})
        if mode == "relist" and (blocked := relist_image_blocked(saved, image_keys)):
            raise HTTPException(409, blocked)
        if saved.get("channel_cat_id") != category:
            raise HTTPException(409, "已建挂牌只支持改价和数量，请保留原类目")
        changing_quantity = mode != "update" or saved.get("qty") != payload.quantity
    elif not image_keys:
        raise HTTPException(422, "请先为这个商品归档至少一张可发布的图片")
    if offer and payload.quantity > balance.available:
        raise HTTPException(409, "上架数量超过当前可售库存")
    if not offer and changing_quantity and payload.quantity > sku.qty_on_hand:
        raise HTTPException(409, "上架数量超过当前在手库存")
    if listing is None:
        listing = CycleSellListing(
            part_id=None,
            condition_bucket=sku.grade,
            pn_id=pn.id,
            sku_id=sku.id,
            publish_detail={"route": OPEN_ROUTE, "shop": shop},
        )
        session.add(listing)
        session.flush()
    if not external_id:
        mapping = session.get(PnListingCategory, pn.id)
        if mapping is None:
            mapping = PnListingCategory(pn_id=pn.id)
            session.add(mapping)
        if mapping.category_id in (None, OPEN_CATEGORY_ID):
            mapping.category_id = OPEN_CATEGORY_ID
            mapping.channel_cat_id = category
            mapping.source = "rule" if category == suggested else "manual"
            mapping.created_by = admin_id
    manual_description = payload.description
    if not offer and mode in {"create", "relist"}:
        draft = listing_draft(pn, sku, standard_listing_copy(pn))
        if blocked := copy_blocked(draft):
            raise HTTPException(409, blocked)
        if mode == "relist" and (blocked := relist_copy_blocked(saved)):
            raise HTTPException(409, blocked)
    if mode == "create":
        if manual_description is None and (
            not offer or (job and job.request.get("content_revision") == offer.revision)
        ):
            manual_description = _failed_create_description(job, shop)
        defaults = offer or draft
        title = defaults.title
        content = manual_description or defaults.description
    else:
        title = saved.get("title")
        content = stored_listing_description(saved)
    if mode in {"create", "relist"}:
        try:
            title = validate_listing_title(title)
            content = validate_listing_description(content)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
    snapshot = {
        "route": OPEN_ROUTE,
        "mode": mode,
        "shop": shop,
        "product_id": external_id,
        "outer_id": str(sku.id),
        "pn_id": str(pn.id),
        "part_id": None,
        "condition_bucket": sku.grade,
        "title": title,
        "content": content,
        "image_keys": image_keys,
        "channel_cat_id": category,
        "qty": payload.quantity,
        "list_price_cents": payload.price,
    }
    if offer:
        snapshot["content_revision"] = offer.revision
    elif mode in {"create", "relist"}:
        snapshot["legacy_content_revision"] = legacy_copy_revision(pn, sku)
    if mode in {"create", "relist"}:
        snapshot["require_title_readback"] = True
    if manual_description is not None or (offer and mode in {"create", "relist"}):
        snapshot["require_content_readback"] = True
    return _enqueue(session, listing, "publish", snapshot, admin_id)


@router.post("/inventory/{sku_id}/description", status_code=202)
def edit_inventory_description(
    sku_id: UUID, payload: DescriptionInput, admin: AdminDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        sku, _, listing, job = _locked_listing(session, sku_id, publishing=True)
        _check_revision(listing, job, payload.expected_revision)
        shop = _shop(request, session, listing, payload.shop)
        if (
            listing is None
            or not listing.external_listing_id
            or listing.publish_detail.get("route") != OPEN_ROUTE
            or listing.publish_status not in {"published", "offline", "draft"}
        ):
            raise HTTPException(409, "只有通过开放平台创建的挂牌可以修改商品简介")
        if session.scalar(select(_legacy_remote(sku.id))):
            raise HTTPException(409, "请先核对旧版闲管家挂牌")
        saved = listing.publish_detail.get("request", {})
        previous = stored_listing_description(saved)
        previous_title = saved.get("title")
        if not isinstance(previous_title, str) or not previous_title.strip():
            raise HTTPException(409, "缺少已确认的商品标题，请先核对闲管家后台")
        if payload.title is None and customer_copy_excluded(previous_title):
            raise HTTPException(409, "旧标题含件况、承诺或来源说明，请同时修改标题")
        if previous is None:
            raise HTTPException(409, "缺少已确认的商品简介，请先核对闲管家后台")
        snapshot = {
            "route": OPEN_ROUTE,
            "mode": "description",
            "shop": shop,
            "outer_id": str(sku.id),
            "product_id": listing.external_listing_id,
            "listing_status": listing.publish_status,
            "previous_content": previous,
            "previous_title": previous_title,
            "content": payload.description,
        }
        if payload.title is not None:
            snapshot["title"] = payload.title
        return _enqueue(session, listing, "publish", snapshot, admin.user.id)


@router.post("/inventory/{sku_id}/delist", status_code=202)
def delist_inventory(
    sku_id: UUID, payload: DelistInput, admin: AdminDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        return _queue_delist(session, sku_id, payload, admin.user.id, request)


def _queue_delist(session, sku_id, payload, admin_id, request):
    sku, _, listing, job = _locked_listing(session, sku_id, publishing=False)
    _check_revision(listing, job, payload.expected_revision)
    shop = _shop(request, session, listing, payload.shop)
    if listing is None or listing.publish_status != "published" or not listing.external_listing_id:
        raise HTTPException(409, "只有通过开放平台在售的挂牌可以下架")
    snapshot = {
        "route": OPEN_ROUTE,
        "shop": shop,
        "outer_id": str(sku.id),
        "product_id": listing.external_listing_id,
    }
    return _enqueue(session, listing, "delist", snapshot, admin_id)


def _enqueue(session, listing, action, snapshot, admin_id):
    job = XgjPublishJob(
        listing_id=listing.id,
        part_id=None,
        condition_bucket=listing.condition_bucket,
        action=action,
        request=snapshot,
        publish_way=1 if action == "publish" else 3,
        confirmed_by=admin_id,
        confirmed_at=now_utc(),
    )
    session.add(job)
    session.flush()
    return {"job_id": job.id, "status": job.status}


def _queue_batch_item(session, item, admin_id, request, balance):
    if item.action == "publish":
        payload = PublishInput.model_validate(item.payload)
        return _queue_publish(session, item.sku_id, payload, admin_id, request, balance)
    return _queue_delist(
        session, item.sku_id, DelistInput.model_validate(item.payload), admin_id, request
    )


@router.post("/inventory/batches", status_code=202)
def create_batch(payload: BatchInput, admin: AdminDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return submit_batch(request, admin.user.id, payload, _queue_batch_item)


@router.get("/inventory/batches")
def recent_batches(
    admin: AdminDep, session: SessionDep, response: Response, limit: int = Query(10, ge=1, le=20)
):
    response.headers["Cache-Control"] = "no-store"
    batches = session.scalars(
        select(XgjListingBatch)
        .where(XgjListingBatch.created_by == admin.user.id)
        .order_by(XgjListingBatch.created_at.desc(), XgjListingBatch.request_id.desc())
        .limit(limit)
    ).all()
    return {"items": batch_results(session, batches)}


@router.get("/inventory/batches/{request_id}")
def batch_detail(request_id: UUID, admin: AdminDep, session: SessionDep, response: Response):
    response.headers["Cache-Control"] = "no-store"
    batch = session.get(XgjListingBatch, {"request_id": request_id, "created_by": admin.user.id})
    if not batch:
        raise HTTPException(404, "批次不存在")
    return batch_results(session, [batch])[0]
