"""库存上架 HTTP 入口，集中注册路由并管理依赖和事务边界。"""

import logging
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, or_, select

from app.api import xgj_review, xgj_shops
from app.api.xgj_batch import BatchInput, batch_results, submit_batch
from app.api.xgj_inventory_commands import (
    _check_revision,
    _enqueue,
    _locked_listing,
    _queue_batch_item,
    _queue_delist,
    _queue_description,
    _queue_publish,
    _shop,
)
from app.api.xgj_inventory_listing import (
    OPEN_CATEGORY_ID,
    OPEN_ROUTE,
    _description,
    _failed_create_description,
    _inventory_item,
    _legacy_remote,
    _publish_mode,
)
from app.api.xgj_inventory_query import inventory_page
from app.api.xgj_inventory_schemas import (
    DelistInput,
    DescriptionInput,
    ImageId,
    ListingDescription,
    ListingTitle,
    PublishInput,
    _parse_image_uuid,
)
from app.auth import AuthDep, SessionDep
from app.cycle_sell_models import CycleSellListing
from app.models import Image
from app.services.gallery import StorageDep
from app.xgj.listing_offer import balances_for_publication, gallery_images
from app.xgj.listing_state import latest_job, listing_revision
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.open_worker import sync_categories
from app.xgj.shops import available_shops
from app.xgj_batch_models import XgjListingBatch
from app.xianguanjia_models import XgjPublishJob, XianguanjiaCategory

# 兼容拆分前的显式导入。新代码直接引用所属模块。
_latest_job = latest_job
_listing_revision = listing_revision

__all__ = [
    "DelistInput",
    "DescriptionInput",
    "ImageId",
    "ListingDescription",
    "ListingTitle",
    "OPEN_CATEGORY_ID",
    "OPEN_ROUTE",
    "PublishInput",
    "_check_revision",
    "_description",
    "_enqueue",
    "_failed_create_description",
    "_inventory_item",
    "_legacy_remote",
    "_locked_listing",
    "_parse_image_uuid",
    "_publish_mode",
    "_shop",
    "batch_detail",
    "categories",
    "create_batch",
    "delist_inventory",
    "edit_inventory_description",
    "inventory",
    "inventory_image",
    "latest_job",
    "listing_media",
    "listing_revision",
    "publish_inventory",
    "recent_batches",
    "router",
    "store_listings",
    "sync_listing_categories",
]

router = APIRouter(prefix="/cycle-sell", tags=["库存上架"])
router.include_router(xgj_shops.router)
router.include_router(xgj_review.router)


@router.get("/store-listings")
def store_listings(
    _actor: AuthDep,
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
        shop_name: str | None = None
        if target:
            with request.app.state.database.sessions() as session:
                names = available_shops(session, settings)
            if target not in names:
                raise HTTPException(409, "请先同步并添加该店铺")
            shop_name = names[target]
        return reader.page(page, page_size, shop=target or None, shop_name=shop_name)
    except OpenApiError as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/inventory")
def inventory(
    _actor: AuthDep,
    session: SessionDep,
    request: Request,
    response: Response,
    q: str = Query(default="", max_length=256),
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=24, ge=1, le=50),
    shop: str | None = Query(default=None, max_length=128),
    include_zero_stock: bool = Query(default=False),
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    return inventory_page(session, settings, q, page, page_size, shop, include_zero_stock)


@router.get("/inventory/images/{image_id}")
def inventory_image(image_id: UUID, _actor: AuthDep, session: SessionDep, storage: StorageDep):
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
    approved_create = {
        "route": OPEN_ROUTE,
        "mode": "create",
        "image_keys": [key],
    }
    approved_edit = {
        "route": OPEN_ROUTE,
        "mode": "description",
        "image_keys": [key],
    }
    # 创建请求可能在官方返回商品 ID 前触发抓图。明确拒绝的请求不再授权，
    # 回执不明及已取得商品 ID 的任务仍需支持核对、编辑和重新上架。
    remotely_used = or_(
        job.result["external_listing_id"].astext.is_not(None),
        and_(
            job.request["mode"].astext == "description",
            job.status.in_(("queued", "running")),
        ),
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
            or_(job.request.contains(approved_create), job.request.contains(approved_edit)),
            CycleSellListing.part_id.is_(None),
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
def categories(_actor: AuthDep, session: SessionDep, response: Response):
    response.headers["Cache-Control"] = "no-store"
    rows = session.scalars(
        select(XianguanjiaCategory)
        .where(XianguanjiaCategory.category_id == OPEN_CATEGORY_ID, XianguanjiaCategory.active)
        .order_by(XianguanjiaCategory.name, XianguanjiaCategory.channel_cat_id)
    )
    return {"items": [{"id": row.channel_cat_id, "name": row.name} for row in rows]}


@router.post("/categories/sync")
def sync_listing_categories(_actor: AuthDep, request: Request, response: Response):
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


@router.post("/inventory/{sku_id}/publish", status_code=202)
def publish_inventory(
    sku_id: UUID, payload: PublishInput, actor: AuthDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    external_balance = None
    if settings.inventree_enabled and settings.inventree_backend == "external":
        with request.app.state.database.sessions() as read_session:
            external_balance = balances_for_publication(read_session, settings, [sku_id]).get(
                sku_id
            )
    with request.app.state.database.sessions.begin() as session:
        return _queue_publish(
            session,
            sku_id,
            payload,
            actor.user.id,
            request,
            external_balance,
            read_balance_after_lock=not (
                settings.inventree_enabled and settings.inventree_backend == "external"
            ),
        )


@router.post("/inventory/{sku_id}/description", status_code=202)
def edit_inventory_description(
    sku_id: UUID, payload: DescriptionInput, actor: AuthDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        return _queue_description(session, sku_id, payload, actor.user.id, request)


@router.post("/inventory/{sku_id}/delist", status_code=202)
def delist_inventory(
    sku_id: UUID, payload: DelistInput, actor: AuthDep, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        return _queue_delist(session, sku_id, payload, actor.user.id, request)


@router.post("/inventory/batches", status_code=202)
def create_batch(payload: BatchInput, actor: AuthDep, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return submit_batch(request, actor.user.id, payload, _queue_batch_item)


@router.get("/inventory/batches")
def recent_batches(
    actor: AuthDep, session: SessionDep, response: Response, limit: int = Query(10, ge=1, le=20)
):
    response.headers["Cache-Control"] = "no-store"
    batches = session.scalars(
        select(XgjListingBatch)
        .where(XgjListingBatch.created_by == actor.user.id)
        .order_by(XgjListingBatch.created_at.desc(), XgjListingBatch.request_id.desc())
        .limit(limit)
    ).all()
    return {"items": batch_results(session, batches)}


@router.get("/inventory/batches/{request_id}")
def batch_detail(request_id: UUID, actor: AuthDep, session: SessionDep, response: Response):
    response.headers["Cache-Control"] = "no-store"
    batch = session.get(XgjListingBatch, {"request_id": request_id, "created_by": actor.user.id})
    if not batch:
        raise HTTPException(404, "批次不存在")
    return batch_results(session, [batch])[0]
