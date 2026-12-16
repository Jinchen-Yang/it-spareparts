"""Administrator inventory and official storefront publication commands."""

from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, exists, func, or_, select

from app.api.xgj_batch import BatchInput, batch_results, submit_batch
from app.auth import AdminDep, SessionDep
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image, now_utc
from app.services.alias_guard import lock_writable_pns
from app.services.gallery import StorageDep
from app.stock_guard import require_legacy
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.xgj.listing_description import (
    default_listing_description,
    stored_listing_description,
    validate_listing_description,
)
from app.xgj.listing_offer import (
    balances_for_publication,
    default_image_ids,
    gallery_images,
    listing_offer,
    listing_sources,
)
from app.xgj.open_api import OpenApiError
from app.xgj_batch_models import XgjListingBatch
from app.xianguanjia_models import PnListingCategory, XgjPublishJob, XianguanjiaCategory

router = APIRouter(prefix="/cycle-sell", tags=["库存上架"])
OPEN_ROUTE = "xgj_open_api"
OPEN_CATEGORY_ID = 0
ListingDescription = Annotated[str, AfterValidator(validate_listing_description)]


class PublishInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quantity: int = Field(ge=1, le=399960)
    price: int = Field(gt=0, le=100_000_000)
    category_id: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")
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

    expected_revision: str = Field(min_length=1, max_length=64)


class DescriptionInput(DelistInput):
    description: ListingDescription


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
    return sku.description.strip() or pn.summary.strip()


def _default_listing_description(pn, sku):
    quality = "好件" if sku.grade == "good" else "坏件"
    return default_listing_description(quality, pn.pn_display, _description(pn, sku))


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
        return stored_listing_description(snapshot)
    return None


@router.get("/store-listings")
def store_listings(
    admin: AdminDep,
    request: Request,
    response: Response,
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=24, ge=1, le=50),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return request.app.state.xgj_store_listings.page(page, page_size)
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
    balances = balances_for_publication(session, settings, sku_ids)
    if settings.inventree_enabled:
        sources = listing_sources(session, [sku for sku, _, _, _ in rows])
    else:
        images_by_sku = default_image_ids(session, sku_ids)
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
                images=[_preview_image(image.id) for image in offer.images],
            )
            if item["publish_mode"] != "create":
                item["listing_description"] = stored_listing_description(saved) or ""
            elif job and job.request.get("content_revision") == offer.revision:
                item["listing_description"] = job.request.get("content") or offer.description
            else:
                item["listing_description"] = offer.description
                item["price"] = offer.default_price
        else:
            item["images"] = [_preview_image(i) for i in images_by_sku.get(sku.id, [])]
            if pn.id in managed_pns:
                item.update(
                    stock=0, stock_known=False, publish_blocked="已由独立仓接管，请核对仓库配置"
                )
        items.append(item)
    return {
        "items": items,
        "total": total,
        "enabled": settings.xgj_open_api_ready,
        "warehouse_enabled": settings.inventree_enabled,
    }


def _preview_image(image_id):
    return {"id": image_id, "url": f"/api/cycle-sell/inventory/images/{image_id}"}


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
        "listing_description": listing_description or _default_listing_description(pn, sku),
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


@router.get("/categories")
def categories(admin: AdminDep, session: SessionDep, response: Response):
    response.headers["Cache-Control"] = "no-store"
    rows = session.scalars(
        select(XianguanjiaCategory)
        .where(XianguanjiaCategory.category_id == OPEN_CATEGORY_ID)
        .order_by(XianguanjiaCategory.name, XianguanjiaCategory.channel_cat_id)
    )
    return {"items": [{"id": row.channel_cat_id, "name": row.name} for row in rows]}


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


def _shop(request, listing=None):
    settings = request.app.state.settings
    if not settings.xgj_open_api_ready:
        raise HTTPException(503, "闲管家开放平台尚未启用或配置不完整")
    shop = settings.xgj_open_api_shop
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
    shop = _shop(request, listing)
    if session.scalar(select(_legacy_remote(sku.id))):
        raise HTTPException(409, "请先核对旧版闲管家挂牌，避免重复上架")
    if session.get(XianguanjiaCategory, (OPEN_CATEGORY_ID, payload.category_id)) is None:
        raise HTTPException(422, "请选择有效的闲鱼类目")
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
        if payload.content_revision is not None:
            raise HTTPException(409, "库存来源已切换，请刷新后重新确认")
        image_query = gallery_images().where(Image.pn_id == pn.id)
        if sku.grade == "good":
            image_query = image_query.where(Image.is_defect.is_(False))
        image_keys = [image.oss_key for image in session.scalars(image_query.limit(9))]
    external_id = listing.external_listing_id if listing else None
    changing_quantity = True
    if external_id:
        saved = listing.publish_detail.get("request", {})
        if saved.get("channel_cat_id") != payload.category_id:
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
            mapping.channel_cat_id = payload.category_id
            mapping.source = "manual"
            mapping.created_by = admin_id
    quality = "好件" if sku.grade == "good" else "坏件"
    manual_description = payload.description
    if not offer and mode == "create" and manual_description is None:
        manual_description = _failed_create_description(job, shop)
    content = manual_description or (
        offer.description if offer else _default_listing_description(pn, sku)
    )
    title = offer.title if offer else f"{quality} {pn.pn_display}"
    if external_id:
        content = stored_listing_description(saved) or ("" if offer else content)
        if offer:
            title = saved.get("title")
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
        "channel_cat_id": payload.category_id,
        "qty": payload.quantity,
        "list_price_cents": payload.price,
    }
    if offer:
        snapshot["content_revision"] = offer.revision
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
        shop = _shop(request, listing)
        if (
            listing is None
            or not listing.external_listing_id
            or listing.publish_detail.get("route") != OPEN_ROUTE
            or listing.publish_status not in {"published", "offline", "draft"}
        ):
            raise HTTPException(409, "只有通过开放平台创建的挂牌可以修改商品简介")
        if session.scalar(select(_legacy_remote(sku.id))):
            raise HTTPException(409, "请先核对旧版闲管家挂牌")
        previous = stored_listing_description(listing.publish_detail.get("request", {}))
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
            "content": payload.description,
        }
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
    shop = _shop(request, listing)
    if (
        listing is None
        or listing.publish_status != "published"
        or not listing.external_listing_id
    ):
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
