"""写前保存唯一阶段，回执未知时仅核对原店铺商品。"""

from typing import Any

from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.xgj.listing_description import stored_listing_description
from app.xgj.open_api import OpenApi, OpenApiError, OpenApiRejected
from app.xgj.publish_fields import (
    check_stock,
    created_content,
    current_cap,
    description_state_matches,
    fields_match,
    listing_is_live,
    provider_quantity,
    read_detail,
    shop_item_id,
    stock_fields,
    stock_matches,
    validated_copy,
)
from app.xgj.publish_queue import Job, JobError, finish, record_step
from app.xgj.store import _image_url

MAX_POLLS = 18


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
    validated_copy(job.request.get("title"), stored_listing_description(job.request))
    expected_content = created_content(job)
    require_title = job.request.get("require_title_readback")
    require_content = require_title or job.request.get("require_content_readback")
    try:
        details, shop = read_detail(api, job.request, product_id)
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


def description_confirmed(details, shop, job) -> bool:
    if not description_state_matches(details, shop, job):
        return False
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
    return copy_ok and images_ok


def reconcile(
    sessions: sessionmaker, api: OpenApi, settings: Settings, job: Job, phase: str
) -> None:
    product_id = int(job.result["external_listing_id"])
    details = shop = None
    try:
        details, shop = read_detail(api, job.request, product_id)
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
        if phase == "wait_description" and description_confirmed(details, shop, job):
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
            cap = current_cap(sessions, settings, job)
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
