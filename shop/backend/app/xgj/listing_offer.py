"""仓库模式下预览、入队、实际发帖共用的 SKU 资料与可售量。"""

import json
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import or_, select, true

from app.cycle_sell_models import CycleSellListing
from app.models import SKU, Image, now_utc
from app.services import warehouse
from app.warehouse_models import WarehouseBinding, WarehouseOffer, WarehouseSku
from app.xgj.listing_description import (
    copy_blocked,
    legacy_listing_source,
    listing_draft,
    relist_copy_blocked,
    standard_listing_copy,
)
from app.xgj.order_inbox import shortage_ids
from app.xgj.publish_receipts import requires_review
from app.xianguanjia_models import XgjPublishJob


def balances_for_publication(session, settings, sku_ids):
    """仓库断线时仍允许看挂牌、下架，绝不以旧在手量替代未知数。"""
    if not settings.inventree_enabled or not sku_ids:
        return {}
    bound = {
        row.sku_id: row
        for row in session.scalars(
            select(WarehouseSku)
            .join(SKU, SKU.id == WarehouseSku.sku_id)
            .join(WarehouseBinding, WarehouseBinding.pn_id == SKU.pn_id)
            .where(
                WarehouseSku.sku_id.in_(sku_ids),
                WarehouseBinding.completed.is_(True),
                WarehouseBinding.local_stock.is_(settings.inventree_backend == "shop"),
                WarehouseBinding.tracked == WarehouseSku.tracked,
            )
        )
    }
    if not bound:
        return {}
    try:
        source = session if settings.inventree_backend == "shop" else settings
        remote = warehouse.read_balances(source, list(bound))
    except warehouse.WarehouseError:
        return {}

    # 远端先于本地完成绑定、或读到落后/冲突的版本时都不能放行。
    result = {}
    for sku_id, local in bound.items():
        row = remote.get(sku_id)
        if row is None or row.tracked != local.tracked or row.version < local.version:
            continue
        if row.version == local.version and (row.available, row.reserved, row.on_hand) != (
            local.available,
            local.reserved,
            local.on_hand,
        ):
            continue
        result[sku_id] = row
    return result


def gallery_images():
    return (
        select(Image)
        .where(
            Image.status == "gallery",
            Image.deleted_at.is_(None),
            Image.has_foreign_watermark.is_(False),
        )
        .order_by(Image.sort_order, Image.created_at, Image.id)
    )


def default_gallery(session, sku_ids):
    if not sku_ids:
        return {}
    images_by_sku = {}
    preview_images = (
        gallery_images()
        .with_only_columns(Image.id, Image.sort_order, Image.created_at, Image.oss_key)
        .where(Image.pn_id == SKU.pn_id, or_(SKU.grade == "bad", Image.is_defect.is_(False)))
        .correlate(SKU)
        .limit(9)
        .lateral("preview_images")
    )
    for row in session.execute(
        select(SKU.id.label("sku_id"), preview_images.c.id, preview_images.c.oss_key)
        .select_from(SKU)
        .join(preview_images, true())
        .where(SKU.id.in_(sku_ids))
        .order_by(preview_images.c.sort_order, preview_images.c.created_at, preview_images.c.id)
    ):
        images_by_sku.setdefault(row.sku_id, []).append(row)
    return images_by_sku


def all_sku_gallery_images(session, skus: list[SKU]) -> dict[UUID, list[Image]]:
    """返回每条 SKU 的全部合规图库图片，供各店铺独立选图与切换首图。"""
    result = {sku.id: [] for sku in skus}
    pn_ids = {sku.pn_id for sku in skus}
    if not pn_ids:
        return result
    by_pn: dict[UUID, list[Image]] = {}
    for image in session.scalars(gallery_images().where(Image.pn_id.in_(pn_ids))):
        by_pn.setdefault(image.pn_id, []).append(image)
    for sku in skus:
        result[sku.id] = [
            image
            for image in by_pn.get(sku.pn_id, [])
            if sku.grade == "bad" or not image.is_defect
        ]
    return result


def resolve_custom_images(session, sku: SKU, image_ids: list[UUID]) -> list[Image]:
    """校验并按管理员指定顺序解析单店铺选图（1–9 张，均须属于当前 PN 合规图库）。"""
    if not 1 <= len(image_ids) <= 9:
        raise ValueError("每个店铺最多选择 1 至 9 张商品图片")
    if len(set(image_ids)) != len(image_ids):
        raise ValueError("同一店铺的选图不能重复")
    found = {
        image.id: image
        for image in session.scalars(gallery_images().where(Image.id.in_(image_ids)))
    }
    ordered = []
    for image_id in image_ids:
        image = found.get(image_id)
        if image is None or image.pn_id != sku.pn_id or (sku.grade != "bad" and image.is_defect):
            raise ValueError("所选图片已失效、带有外部水印或不适用于当前件况")
        ordered.append(image)
    return ordered


def relist_image_blocked(saved: dict, keys: list[str]) -> str | None:
    # 闲管家重上只调整原商品的价量，不能用图库新图代替远端原图。
    if not keys or saved.get("image_keys") != keys:
        return "原挂牌选图已变化，请先核对店铺图片再重新上架"
    return None


def relist_image_blocked_by_gallery(saved: dict, available_keys: set[str]) -> str | None:
    # 多店铺独立选图时，只需确认原挂牌选中的每张图仍在当前 SKU 的合规图库中。
    saved_keys = saved.get("image_keys")
    if (
        not isinstance(saved_keys, list)
        or not 1 <= len(saved_keys) <= 9
        or not all(isinstance(key, str) and key in available_keys for key in saved_keys)
        or len(set(saved_keys)) != len(saved_keys)
    ):
        return "原挂牌选图已变化，请先核对店铺图片再重新上架"
    return None


def preview_image(image_id: UUID):
    return {"id": image_id, "url": f"/api/cycle-sell/inventory/images/{image_id}"}


@dataclass(frozen=True)
class ListingSource:
    offer: WarehouseOffer | None
    images: list[Image]
    shortage: bool


def listing_sources(session, skus: list[SKU]) -> dict[UUID, ListingSource]:
    """整页加载运营资料，单条写入前也使用同一套选图规则。"""
    sku_ids = {sku.id for sku in skus}
    if not sku_ids:
        return {}
    shortages = shortage_ids(session, sku_ids)
    offers = {
        row.sku_id: row
        for row in session.scalars(select(WarehouseOffer).where(WarehouseOffer.sku_id.in_(sku_ids)))
    }
    images = listing_images(session, skus, offers)
    return {
        sku.id: ListingSource(offers.get(sku.id), images[sku.id], sku.id in shortages)
        for sku in skus
    }


def listing_images(
    session, skus: list[SKU], offers: dict[UUID, WarehouseOffer]
) -> dict[UUID, list[Image]]:
    """库房和上架页按同一套规则批量解析首发图，保持手选顺序。"""
    sku_ids = {sku.id for sku in skus}
    image_ids = {
        key: [UUID(image_id) for image_id in offer.image_ids]
        for key, offer in offers.items()
        if offer.image_ids
    }
    for sku_id, images in default_gallery(session, sku_ids - image_ids.keys()).items():
        image_ids[sku_id] = [image.id for image in images]
    ids = {image_id for chosen in image_ids.values() for image_id in chosen}
    if not ids:
        return {sku.id: [] for sku in skus}
    images = {
        image.id: image for image in session.scalars(gallery_images().where(Image.id.in_(ids)))
    }

    result = {}
    for sku in skus:
        chosen = image_ids.get(sku.id, [])
        valid = [
            image
            for image_id in chosen
            if (image := images.get(image_id)) is not None
            and image.pn_id == sku.pn_id
            and (sku.grade == "bad" or not image.is_defect)
        ]
        # 指定过的图一旦撤销，不能拿另一张图默默替换，也不能只发残余部分。
        if len(chosen) > 9 or len(chosen) != len(set(chosen)) or len(valid) != len(chosen):
            valid = []
        result[sku.id] = valid
    return result


@dataclass(frozen=True)
class ListingOffer:
    revision: str
    title: str
    description: str
    images: list[Image]
    default_price: int | None
    blocked: str | None

    @property
    def keys(self):
        return [image.oss_key for image in self.images]


def legacy_copy_revision(pn, sku, *, preview: bool = False) -> str:
    """队列沿用旧发布进程复核的来源版本。页面确认还需覆盖实际使用的兜底文案。"""
    standard = standard_listing_copy(pn)
    source = legacy_listing_source(pn, sku, standard)
    fingerprint = [
        str(sku.id),
        str(pn.id),
        sku.grade,
        sku.desc_status,
        source.title,
        source.description,
        source.structured,
        pn.gallery_revision,
        pn.catalog_revision,
    ]
    if preview:
        draft = listing_draft(pn, sku, standard)
        if draft != source:
            fingerprint.extend([draft.title, draft.description])
    return sha256(json.dumps(fingerprint).encode()).hexdigest()


def listing_offer(
    session,
    pn,
    sku,
    balance,
    mode: str,
    saved: dict,
    *,
    source: ListingSource | None = None,
    check_stock_cap: bool = False,
    available_keys: set[str] | None = None,
) -> ListingOffer:
    source = source or listing_sources(session, [sku])[sku.id]
    offer = source.offer
    price = offer.price_cents if offer else None
    images = source.images
    draft = listing_draft(pn, sku, standard_listing_copy(pn))
    title, description = draft.title, draft.description
    blocked = None
    if check_stock_cap:
        if source.shortage:
            blocked = "该商品有未解决的缺货订单，暂停销售"
        elif balance is None:
            blocked = "可售量未知，请先核对仓库绑定与连接"
        elif balance.available <= 0:
            blocked = "没有可售库存"
    if not blocked and mode in {"create", "relist"}:
        blocked = copy_blocked(draft)
    if not blocked and mode == "create" and not images:
        blocked = "请先核对该件况的上架图片，选图为空或已失效"
    elif not blocked and mode == "relist":
        # 重上沿用原商品。已撤图或被改为瑕疵图时不能继续使用原图。
        blocked = relist_copy_blocked(saved)
        if not blocked:
            if available_keys is not None:
                blocked = relist_image_blocked_by_gallery(saved, available_keys)
            else:
                blocked = relist_image_blocked(saved, [image.oss_key for image in images])
    fingerprint = [
        str(sku.id),
        sku.grade,
        str(pn.id),
        pn.pn_display,
        title,
        description,
        sku.desc_status,
        pn.gallery_revision,
        pn.catalog_revision,
        price,
        offer.version if offer else None,
        [(str(im.id), im.oss_key, im.is_defect) for im in images],
        ((balance.version, balance.available) if balance is not None else None)
        if check_stock_cap
        else None,
    ]
    revision = sha256(json.dumps(fingerprint).encode()).hexdigest()
    return ListingOffer(revision, title, description, images, price, blocked)


def queue_sold_out(session, sku_id: UUID, shop: str, available: int = 0) -> UUID | None:
    """按已查实的余量下调或下架。只对指定店铺既有挂牌执行，绝不补量。"""
    if type(available) is not int or available < 0:
        return None
    listing = session.scalar(
        select(CycleSellListing)
        .where(
            CycleSellListing.sku_id == sku_id,
            CycleSellListing.part_id.is_(None),
            CycleSellListing.shop_login == shop,
            CycleSellListing.publish_status == "published",
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if not listing or not listing.external_listing_id:
        return None
    detail = listing.publish_detail
    if detail.get("route") != "xgj_open_api" or detail.get("shop") != shop:
        return None
    previous = detail.get("request", {})
    if available and (type(previous.get("qty")) is not int or previous["qty"] <= available):
        return None
    latest = session.scalar(
        select(XgjPublishJob)
        .where(XgjPublishJob.listing_id == listing.id)
        .order_by(XgjPublishJob.created_at.desc(), XgjPublishJob.id.desc())
        .limit(1)
    )
    if latest and (
        latest.status in {"queued", "running"}
        or requires_review(latest)
        or (
            latest.status == "failed"
            and latest.request.get("warehouse_limit") == available
            and (latest.finished_at or latest.updated_at) > now_utc() - timedelta(minutes=5)
        )
    ):
        return None
    snapshot = {
        "route": "xgj_open_api",
        "shop": shop,
        "outer_id": str(sku_id),
        "product_id": listing.external_listing_id,
        "warehouse_limit": available,
    }
    if available:
        snapshot.update(
            mode="reduce", qty=available, list_price_cents=previous.get("list_price_cents")
        )
    job = XgjPublishJob(
        listing_id=listing.id,
        condition_bucket=listing.condition_bucket,
        action="publish" if available else "delist",
        publish_way=3,
        request=snapshot,
    )
    session.add(job)
    session.flush()
    return job.id


def queue_sku_stock_caps(session, sku_id: UUID, available: int) -> list[UUID]:
    """对同一 SKU 下所有在售店铺统一收紧可售上限。"""
    if type(available) is not int or available < 0:
        return []
    shops = list(
        session.scalars(
            select(CycleSellListing.shop_login)
            .where(
                CycleSellListing.sku_id == sku_id,
                CycleSellListing.part_id.is_(None),
                CycleSellListing.publish_status == "published",
                CycleSellListing.shop_login.is_not(None),
            )
            .order_by(CycleSellListing.shop_login)
        )
    )
    queued = []
    for shop in shops:
        if job_id := queue_sold_out(session, sku_id, shop, available):
            queued.append(job_id)
    return queued
