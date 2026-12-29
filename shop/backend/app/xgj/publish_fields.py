"""官方挂牌提交与回读共用的快照、商品字段和店铺一致性校验。"""

from urllib.parse import quote
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU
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
    relist_image_blocked_by_gallery,
)
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.order_inbox import has_shortage
from app.xgj.publish_queue import Job, JobError
from app.xgj.shops import shop_pro_map
from app.xgj.store import _image_url

BUSINESS_FIELDS = {"item_biz_type": 2, "sp_biz_type": 9}


def stock_fields(request: dict) -> dict:
    quantity = request.get("qty")
    price = request.get("list_price_cents")
    if type(quantity) is not int or not 1 <= quantity <= 399960:
        raise JobError("挂出数量必须在 1 至 399960 之间")
    if type(price) is not int or price < 1:
        raise JobError("标价必须大于零")
    return {"stock": quantity, "price": price}


def current_cap(sessions: sessionmaker, settings: Settings, job: Job) -> int | None:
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
                    image.oss_key
                    for image in all_sku_gallery_images(session, [sku]).get(sku.id, [])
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


def validated_copy(title: str, description: str) -> tuple[str, str]:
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
    title, content = validated_copy(request.get("title"), stored_listing_description(request))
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


def read_detail(api: OpenApi, request: dict, product_id: int) -> tuple[dict, dict]:
    details = api.post("product/detail", {"product_id": product_id})
    if not isinstance(details, dict):
        raise OpenApiError("开放平台未返回商品详情")
    if str(details.get("product_id")) != str(product_id):
        raise OpenApiError("开放平台商品详情与请求不一致")
    shops = details.get("publish_shop")
    if details.get("outer_id") != request.get("outer_id") or not isinstance(shops, list):
        raise JobError("远端商品编码无法关联到本地 SKU")
    owned_shops = [shop for shop in shops if isinstance(shop, dict)]
    if len(owned_shops) != 1 or owned_shops[0].get("user_name") != request["shop"]:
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
    if (
        settings.inventree_enabled
        and settings.xgj_auto_stock_cap_enabled
        and not fields_match(details, {"price": previous.get("list_price_cents")})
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


def shop_item_id(shop: dict | None) -> str | None:
    item_id = (shop or {}).get("item_id")
    return str(item_id) if item_id and str(item_id) != "0" else None
