"""分页读取库存，按 SKU 和原店铺组装挂牌视图。"""

from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select

from app.api.xgj_inventory_listing import OPEN_CATEGORY_ID, _inventory_item, _legacy_remote
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.xgj.listing_description import customer_copy_excluded, stored_listing_description
from app.xgj.listing_offer import (
    all_sku_gallery_images,
    balances_for_publication,
    default_gallery,
    legacy_copy_revision,
    listing_offer,
    listing_sources,
    preview_image,
    relist_image_blocked_by_gallery,
)
from app.xgj.recommend import catalog, category_for, sold_prices
from app.xgj.shops import available_shops, shop_pro_map
from app.xianguanjia_models import PnListingCategory, XgjPublishJob, XianguanjiaCategory


def _inventory_rows(session, settings, q, page, page_size, include_zero_stock):
    has_inventory = SKU.qty_on_hand > 0
    if settings.inventree_enabled:
        has_inventory = or_(has_inventory, exists().where(WarehouseSku.sku_id == SKU.id))
    has_open_listing = exists().where(
        CycleSellListing.sku_id == SKU.id, CycleSellListing.part_id.is_(None)
    )
    legacy = _legacy_remote(SKU.id).correlate(SKU, PN)
    term = q.strip()
    active_pn = and_(PN.catalog_active.is_(True), PN.merged_into_id.is_(None))
    if include_zero_stock or term:
        visibility = or_(active_pn, has_open_listing, legacy)
    else:
        visibility = or_(and_(active_pn, has_inventory), has_open_listing, legacy)
    rows_query = (
        select(SKU, PN, legacy.label("legacy")).join(PN, PN.id == SKU.pn_id).where(visibility)
    )
    if term:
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
    return total, rows


def _page_listings(session, sku_ids):
    all_listings = (
        session.scalars(
            select(CycleSellListing)
            .where(CycleSellListing.sku_id.in_(sku_ids), CycleSellListing.part_id.is_(None))
            .order_by(CycleSellListing.shop_login, CycleSellListing.id)
        ).all()
        if sku_ids
        else []
    )
    listings_by_sku: dict[UUID, dict[str, CycleSellListing]] = {}
    listing_ids = []
    for listing in all_listings:
        owner_login = listing.shop_login or listing.publish_detail.get("shop") or ""
        listings_by_sku.setdefault(listing.sku_id, {})[owner_login] = listing
        listing_ids.append(listing.id)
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
    latest_jobs = (
        {
            job.listing_id: job
            for job in session.scalars(
                select(XgjPublishJob)
                .join(recent_jobs, recent_jobs.c.id == XgjPublishJob.id)
                .where(recent_jobs.c.rank == 1)
            )
        }
        if listing_ids
        else {}
    )
    return listings_by_sku, latest_jobs


def inventory_page(session, settings, q, page, page_size, shop, include_zero_stock):
    check_cap = settings.xgj_auto_stock_cap_enabled
    total, rows = _inventory_rows(session, settings, q, page, page_size, include_zero_stock)
    skus = [sku for sku, _, _ in rows]
    pn_ids = {pn.id for _, pn, _ in rows}
    sku_ids = [sku.id for sku in skus]
    listings_by_sku, latest_jobs = _page_listings(session, sku_ids)
    categories = XianguanjiaCategory
    mappings = {
        row.pn_id: row.channel_cat_id
        for row in session.scalars(
            select(PnListingCategory)
            .join(categories, categories.channel_cat_id == PnListingCategory.channel_cat_id)
            .where(PnListingCategory.pn_id.in_(pn_ids), categories.category_id == OPEN_CATEGORY_ID)
        )
    }
    names, choices = catalog(session)
    prices = sold_prices(session, sku_ids)
    shops = available_shops(session, settings)
    pro_map = shop_pro_map(session, settings)
    default_shop = settings.xgj_open_api_shop.strip()
    requested_shop = shop.strip() if isinstance(shop, str) and shop.strip() else None
    preferred_shop = requested_shop or (
        default_shop if default_shop in shops else (next(iter(shops)) if shops else default_shop)
    )
    balances = balances_for_publication(session, settings, sku_ids)
    gallery_by_sku = all_sku_gallery_images(session, skus)
    if settings.inventree_enabled:
        sources = listing_sources(session, skus)
    else:
        images_by_sku = default_gallery(session, sku_ids)
        managed_pns = set(
            session.scalars(
                select(WarehouseBinding.pn_id).where(WarehouseBinding.pn_id.in_(pn_ids))
            )
        )

    def build_view(sku, pn, listing, job, is_legacy, owner_shop):
        available_images = gallery_by_sku.get(sku.id, [])
        image_by_key = {image.oss_key: image for image in available_images}
        available_keys = set(image_by_key.keys())
        item = _inventory_item(sku, pn, listing, job, is_legacy, mappings.get(pn.id))
        saved = listing.publish_detail.get("request", {}) if listing else {}
        if settings.inventree_enabled:
            balance = balances.get(sku.id)
            offer = listing_offer(
                session,
                pn,
                sku,
                balance,
                item["publish_mode"],
                saved,
                source=sources[sku.id],
                check_stock_cap=check_cap,
                available_keys=available_keys,
            )
            default_images = offer.images
            title = saved.get("title")
            if item["publish_mode"] == "create":
                title = offer.title
                if job and job.action == "publish" and job.status == "failed":
                    title = job.request.get("title") or title
            item.update(
                title=title,
                description=offer.description,
                stock_known=balance is not None,
                stock=balance.available if balance is not None else 0,
                on_hand=balance.on_hand if balance is not None else None,
                publish_blocked=offer.blocked,
                content_revision=offer.revision,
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
            default_images = images_by_sku.get(sku.id, [])
            if item["publish_mode"] == "relist" and not item["publish_blocked"]:
                item["publish_blocked"] = relist_image_blocked_by_gallery(saved, available_keys)
            if pn.id in managed_pns:
                item.update(
                    stock=0, stock_known=False, publish_blocked="已由库房接管，请核对库存配置"
                )
        saved_keys = (
            saved.get("image_keys")
            if listing is not None and isinstance(saved.get("image_keys"), list)
            else None
        )
        if saved_keys:
            resolved_images = [
                image_by_key[key] for key in saved_keys if key in image_by_key
            ]
            item["images"] = [preview_image(image.id) for image in resolved_images]
            item["image_ids"] = [str(image.id) for image in resolved_images]
        else:
            item["images"] = [preview_image(image.id) for image in default_images]
            item["image_ids"] = [str(image.id) for image in default_images]
        item.update(
            shop=owner_shop,
            shop_name=shops.get(owner_shop, owner_shop) if owner_shop else "",
            shop_locked=listing is not None,
        )
        if owner_shop and owner_shop not in shops:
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
        if listing is not None:
            item["external_listing_id"] = listing.external_listing_id
            item["item_id"] = listing.publish_detail.get("result", {}).get("item_id")
        return item

    items = []
    for sku, pn, is_legacy in rows:
        sku_listings = listings_by_sku.get(sku.id, {})
        if requested_shop is not None:
            target_shop = requested_shop
        elif preferred_shop in sku_listings or len(sku_listings) != 1:
            target_shop = preferred_shop
        else:
            target_shop = next(iter(sku_listings))
        active_listing = sku_listings.get(target_shop)
        active_job = latest_jobs.get(active_listing.id) if active_listing is not None else None
        item = build_view(sku, pn, active_listing, active_job, is_legacy, target_shop)
        item["gallery_images"] = [
            preview_image(image.id) for image in gallery_by_sku.get(sku.id, [])
        ]
        sku_defaults = (
            sources[sku.id].images
            if settings.inventree_enabled
            else images_by_sku.get(sku.id, [])
        )
        item["default_images"] = [preview_image(image.id) for image in sku_defaults]
        if settings.inventree_enabled:
            # 当前店的 price 可能是挂牌价或历史成交价，其他店新建只能继承 SKU 库房价。
            default_offer = sources[sku.id].offer
            item["default_price_cents"] = default_offer.price_cents if default_offer else None
        item["listings"] = [
            build_view(
                sku,
                pn,
                shop_listing,
                latest_jobs.get(shop_listing.id),
                is_legacy,
                shop_key,
            )
            for shop_key, shop_listing in sku_listings.items()
        ]
        items.append(item)
    return {
        "items": items,
        "total": total,
        "enabled": settings.xgj_open_api_ready,
        "warehouse_enabled": settings.inventree_enabled,
        "auto_stock_cap_enabled": check_cap,
        "shops": [
            dict(login=key, name=value, is_pro=pro_map.get(key))
            for key, value in shops.items()
        ],
    }
