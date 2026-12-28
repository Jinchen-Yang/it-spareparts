"""Read the configured shop's active listings from the official API."""

import logging
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.xgj.open_api import OpenApi, OpenApiError

PROVIDER_PAGE_SIZE = 20
CACHE_SECONDS = 20
logger = logging.getLogger("httpx")


def _integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 20:
        return int(value)
    return None


def _product_id(value):
    identifier = _integer(value)
    return str(identifier) if identifier else None


def _image_url(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.username is None and url.hostname:
            if url.scheme == "https":
                return value
            if url.scheme == "http" and url.netloc == "img.alicdn.com":
                return url._replace(scheme="https").geturl()
    except ValueError:
        pass
    return None


def _shops(product):
    shops = product.get("publish_shop")
    return shops if isinstance(shops, list) else ()


def read_active_listings(api: OpenApi, shop: str) -> list[dict]:
    rows = []
    seen = set()
    deadline = monotonic() + 25
    for page in range(1, 101):
        result = api.post(
            "product/list",
            {
                "page_no": page,
                "page_size": PROVIDER_PAGE_SIZE,
                "sale_status": 2,
            },
        )
        products = result.get("list") if isinstance(result, dict) else result
        if not isinstance(products, list):
            raise OpenApiError("闲管家商品列表格式与预期不一致")
        for brief in products:
            if monotonic() >= deadline:
                raise OpenApiError("查询店铺在售商品超时，请稍后刷新")
            if not isinstance(brief, dict) or not (
                identifier := _product_id(brief.get("product_id"))
            ):
                raise OpenApiError("闲管家商品记录缺少商品 ID")
            if identifier in seen:
                continue
            seen.add(identifier)
            # Read the official posting record when list rows only expose merchant-level data.
            details = brief
            storefronts = _shops(brief)
            has_listing_identity = storefronts and all(
                isinstance(row, dict)
                and isinstance(row.get("user_name"), str)
                and row["user_name"]
                and _product_id(row.get("item_id"))
                and _integer(row.get("status")) is not None
                for row in storefronts
            )
            if not has_listing_identity or brief.get("product_status") is None:
                details = api.post("product/detail", {"product_id": int(identifier)})
                if (
                    not isinstance(details, dict)
                    or _product_id(details.get("product_id")) != identifier
                ):
                    raise OpenApiError("闲管家商品详情与列表不一致")
                storefronts = _shops(details)
            if _integer(details.get("product_status")) != 22:
                continue
            posting = next(
                (
                    row
                    for row in storefronts
                    if isinstance(row, dict)
                    and row.get("user_name") == shop
                    and _product_id(row.get("item_id"))
                    and (
                        _integer(row.get("status")) == 1
                        or (
                            row.get("status") is None
                            and row.get("publish_status") is None
                            and len(storefronts) == 1
                        )
                    )
                ),
                None,
            )
            if posting is None:
                continue
            images = posting.get("images")
            title = posting.get("title") or details.get("title") or brief.get("title")
            rows.append(
                {
                    "product_id": identifier,
                    "item_id": _product_id(posting.get("item_id")),
                    "title": title if isinstance(title, str) and title.strip() else identifier,
                    "price": _integer(details.get("price", brief.get("price"))),
                    "quantity": _integer(details.get("stock", brief.get("stock"))),
                    "image_url": next(
                        (url for item in images if (url := _image_url(item))),
                        None,
                    )
                    if isinstance(images, list)
                    else None,
                }
            )
        if not products:
            return rows
        total = _integer(result.get("count")) if isinstance(result, dict) else None
        if total is not None:
            if len(seen) >= total:
                return rows
        elif len(products) < PROVIDER_PAGE_SIZE:
            return rows
    raise OpenApiError("店铺在售商品超过当前接口的分页范围")


class StoreListings:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = Lock()
        self._rows: list[dict] = []
        self._expires_at = 0.0

    def page(self, page: int, page_size: int) -> dict:
        if not self.settings.xgj_open_api_read_enabled:
            raise OpenApiError("闲管家店铺读取尚未启用")
        shop = self.settings.xgj_open_api_shop.strip()
        if not (
            shop
            and self.settings.xgj_open_api_app_key.get_secret_value().strip()
            and self.settings.xgj_open_api_app_secret.get_secret_value().strip()
        ):
            raise OpenApiError("验收环境尚未配置闲管家开放平台凭据")
        with self._lock:
            if monotonic() >= self._expires_at:
                # Official signatures are sent in query parameters. Keep them out of HTTP logs.
                logger.setLevel(logging.WARNING)
                with httpx.Client(
                    timeout=self.settings.xgj_open_api_timeout_seconds, follow_redirects=False
                ) as client:
                    self._rows = read_active_listings(OpenApi(client, self.settings), shop)
                self._expires_at = monotonic() + CACHE_SECONDS
            start = (page - 1) * page_size
            return {
                "items": self._rows[start : start + page_size],
                "total": len(self._rows),
                "shop": self.settings.xgj_open_api_shop_name.strip() or shop,
            }
