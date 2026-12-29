"""根据已提交阶段分派新建、改价、下架与图文编辑操作。"""

from urllib.parse import quote

from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.xgj.listing_description import stored_listing_description
from app.xgj.open_api import OpenApi, OpenApiError, OpenApiRejected
from app.xgj.publish_confirmation import begin_remote_write, publish, reconcile
from app.xgj.publish_fields import (
    check_stock,
    create_payload,
    current_cap,
    description_shop_fields,
    description_state_matches,
    fields_match,
    listing_is_live,
    provider_quantity,
    read_detail,
    shop_item_id,
    stock_fields,
    stock_matches,
    update_fields,
    validated_copy,
)
from app.xgj.publish_queue import Job, JobError, finish, record_draft, record_step
from app.xgj.publish_receipts import WAIT_PHASES
from app.xgj.shops import available_shops, scope
from app.xgj.store import _image_url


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
    if phase in WAIT_PHASES:
        reconcile(sessions, api, settings, job, phase)
        return

    if phase is not None:
        finish(sessions, job, error="无法识别任务阶段，请核对平台回执", needs_review=True)
        return

    mode = job.request.get("mode")
    if job.action == "publish" and mode == "create":
        _create(sessions, api, settings, job)
        return

    identifier = str(job.request.get("product_id") or "")
    if not identifier.isdigit() or int(identifier) <= 0:
        raise JobError("任务缺少有效闲管家商品 ID")
    product_id = int(identifier)
    details, shop = read_detail(api, job.request, product_id)
    status = details.get("product_status")
    if "warehouse_limit" in job.request:
        cap = current_cap(sessions, settings, job)
        if cap is None or cap != job.request["warehouse_limit"]:
            raise JobError("可售库存已变化或未知，等待下次对账")
        if mode == "reduce":
            _reduce(sessions, api, job, product_id, details, shop, cap)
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
        _edit_description(sessions, api, settings, job, product_id, details, shop)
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
    _relist(sessions, api, settings, job, product_id, details, shop)


def _create(sessions, api, settings, job) -> None:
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
        finish(sessions, job, error="创建结果未知，请按商家编码核对闲管家后台", needs_review=True)
        return
    product_id = int(identifier)
    record_draft(sessions, job, product_id)
    publish(sessions, api, settings, job, product_id)


def _reduce(sessions, api, job, product_id, details, shop, cap) -> None:
    if not listing_is_live(details, shop):
        raise JobError("远端商品已不在售，请核对闲管家后台")
    # 只允许缩减，禁止补回已售余量、改价或重新上架。
    with sessions() as session:
        listing = session.get(CycleSellListing, job.listing_id)
        previous = listing.publish_detail.get("request", {})
    remote = provider_quantity(details)
    if remote is None or not fields_match(details, {"price": job.request["list_price_cents"]}):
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


def _edit_description(sessions, api, settings, job, product_id, details, shop) -> None:
    if not description_state_matches(details, shop, job):
        raise JobError("远端商品状态或店铺已变化，请核对闲管家后台")
    current_title = shop.get("title")
    title, content = validated_copy(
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


def _relist(sessions, api, settings, job, product_id, details, shop) -> None:
    check_stock(sessions, settings, job)
    validated_copy(job.request.get("title"), stored_listing_description(job.request))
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
