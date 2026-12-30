"""在调用方事务中锁定挂牌、验证原快照并写入官方发布队列。"""

from fastapi import HTTPException
from sqlalchemy import select

from app.api.xgj_inventory_listing import (
    OPEN_CATEGORY_ID,
    OPEN_ROUTE,
    _failed_create_description,
    _legacy_remote,
    _publish_mode,
)
from app.api.xgj_inventory_schemas import DelistInput, PublishInput
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image, now_utc
from app.services.alias_guard import lock_writable_pns
from app.stock_guard import require_legacy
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
    all_sku_gallery_images,
    balances_for_publication,
    gallery_images,
    legacy_copy_revision,
    listing_offer,
    relist_image_blocked_by_gallery,
    resolve_custom_images,
)
from app.xgj.listing_state import latest_job, listing_revision
from app.xgj.publish_receipts import requires_review
from app.xgj.recommend import catalog, category_for
from app.xgj.shops import available_shops, shop_pro_map
from app.xianguanjia_models import PnListingCategory, XgjPublishJob


def _check_revision(listing, job, expected_revision):
    if listing_revision(listing, job) != expected_revision:
        raise HTTPException(409, "挂牌状态已更新，请刷新后重新确认")


def _locked_listing(session, sku_id, shop_login: str, *, publishing):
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
        .where(
            CycleSellListing.sku_id == sku_id,
            CycleSellListing.part_id.is_(None),
            CycleSellListing.shop_login == shop_login,
        )
        .with_for_update()
    )
    job = session.scalar(latest_job(listing.id)) if listing is not None else None
    if job is not None and (job.status in ("queued", "running") or requires_review(job)):
        raise HTTPException(409, "该商品在此店铺有待处理的任务或待核实的远端结果")
    return sku, pn, listing, job


def _shop(request, session, requested):
    settings = request.app.state.settings
    if not settings.xgj_open_api_ready:
        raise HTTPException(503, "闲管家开放平台尚未启用或配置不完整")
    shop = (
        requested.strip() if isinstance(requested, str) else ""
    ) or settings.xgj_open_api_shop.strip()
    if not shop:
        raise HTTPException(503, "未配置默认闲鱼店铺，请先同步并选择店铺")
    if shop not in available_shops(session, settings):
        raise HTTPException(409, "店铺未添加或授权已过期，请先同步店铺")
    return shop


def _queue_publish(
    session,
    sku_id,
    payload,
    admin_id,
    request,
    balance,
    *,
    read_balance_after_lock: bool = False,
):
    settings = request.app.state.settings
    check_cap = settings.xgj_auto_stock_cap_enabled
    shop = _shop(request, session, payload.shop)
    if shop_pro_map(session, settings).get(shop) is False and payload.quantity > 1:
        raise HTTPException(422, "非鱼小铺账号单件商品只能挂 1 件库存")
    sku, pn, listing, job = _locked_listing(session, sku_id, shop, publishing=True)
    if read_balance_after_lock and settings.inventree_enabled:
        balance = balances_for_publication(session, settings, [sku_id]).get(sku_id)
    _check_revision(listing, job, payload.expected_revision)
    mode = payload.mode
    if _publish_mode(listing) != mode:
        raise HTTPException(409, "挂牌操作已变化，请刷新后重新确认")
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
    available_keys = {
        image.oss_key for image in all_sku_gallery_images(session, [sku]).get(sku.id, [])
    }
    offer = None
    saved = listing.publish_detail.get("request", {}) if listing else {}
    if settings.inventree_enabled:
        offer = listing_offer(
            session,
            pn,
            sku,
            balance,
            mode,
            saved,
            check_stock_cap=check_cap,
            available_keys=available_keys,
        )
        if offer.blocked:
            raise HTTPException(503 if (check_cap and balance is None) else 409, offer.blocked)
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
    if mode == "create" and payload.image_ids is not None:
        try:
            image_keys = [
                image.oss_key for image in resolve_custom_images(session, sku, payload.image_ids)
            ]
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
    external_id = listing.external_listing_id if listing else None
    changing_quantity = True
    if external_id:
        if mode == "relist" and (blocked := relist_image_blocked_by_gallery(saved, available_keys)):
            raise HTTPException(409, blocked)
        if saved.get("channel_cat_id") != category:
            raise HTTPException(409, "已建挂牌只支持改价和数量，请保留原类目")
        changing_quantity = mode != "update" or saved.get("qty") != payload.quantity
    elif not image_keys:
        raise HTTPException(422, "请先为这个商品归档至少一张可发布的图片")
    if check_cap:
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
            shop_login=shop,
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
    manual_title = payload.title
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
        title = manual_title or defaults.title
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


def _queue_description(session, sku_id, payload, admin_id, request):
    shop = _shop(request, session, payload.shop)
    sku, _, listing, job = _locked_listing(session, sku_id, shop, publishing=True)
    _check_revision(listing, job, payload.expected_revision)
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
    if payload.image_ids is not None:
        try:
            snapshot["image_keys"] = [
                image.oss_key
                for image in resolve_custom_images(session, sku, payload.image_ids)
            ]
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
    return _enqueue(session, listing, "publish", snapshot, admin_id)


def _queue_delist(session, sku_id, payload, admin_id, request):
    shop = _shop(request, session, payload.shop)
    sku, _, listing, job = _locked_listing(session, sku_id, shop, publishing=False)
    _check_revision(listing, job, payload.expected_revision)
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
