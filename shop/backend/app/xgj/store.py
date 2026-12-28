"""Read the configured shop's active listings from the official API."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.xgj.open_api import OpenApi, OpenApiError

PROVIDER_PAGE_SIZE = 100
CACHE_SECONDS = 20
DETAIL_CACHE_SECONDS = 180
DETAIL_CACHE_SPREAD_SECONDS = 120
DETAIL_WORKERS = 8
STORE_MIN_INTERVAL_SECONDS = 0.055
DEADLINE_SECONDS = 90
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


def _has_listing_identity(brief: dict) -> bool:
    storefronts = _shops(brief)
    return bool(
        storefronts
        and brief.get("product_status") is not None
        and all(
            isinstance(row, dict)
            and isinstance(row.get("user_name"), str)
            and row["user_name"]
            and _product_id(row.get("item_id"))
            and _integer(row.get("status")) is not None
            for row in storefronts
        )
    )


def _brief_version(brief: dict) -> tuple | None:
    updated_at = _integer(brief.get("update_time"))
    if not updated_at:
        return None
    return (
        updated_at,
        brief.get("product_status"),
        brief.get("price"),
        brief.get("stock"),
        brief.get("online_time"),
        brief.get("offline_time"),
        brief.get("title"),
    )


def _detail_ttl(identifier: str) -> float:
    spread = (int(identifier) % 13) * (DETAIL_CACHE_SPREAD_SECONDS / 12.0)
    return DETAIL_CACHE_SECONDS + spread


def read_merchant_products(
    api: OpenApi,
    *,
    detail_cache: dict[str, tuple[tuple, float, dict]] | None = None,
    max_workers: int = 1,
    deadline_seconds: float = DEADLINE_SECONDS,
) -> list[tuple[str, dict, dict]]:
    briefs: list[tuple[str, dict]] = []
    seen: set[str] = set()
    deadline = monotonic() + deadline_seconds
    exhausted = False
    for page in range(1, 101):
        if monotonic() >= deadline:
            raise OpenApiError("查询店铺在售商品超时，请稍后刷新")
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
            briefs.append((identifier, brief))
        if not products:
            exhausted = True
            break
        total = _integer(result.get("count")) if isinstance(result, dict) else None
        if total is not None:
            if len(seen) >= total:
                exhausted = True
                break
        elif len(products) < PROVIDER_PAGE_SIZE:
            exhausted = True
            break
    if not exhausted:
        raise OpenApiError("店铺在售商品超过当前接口的分页范围")

    now = monotonic()
    resolved: dict[str, dict] = {}
    missing: list[tuple[str, dict, tuple | None]] = []
    next_cache: dict[str, tuple[tuple, float, dict]] = {}
    for identifier, brief in briefs:
        if _has_listing_identity(brief):
            resolved[identifier] = brief
            continue
        version = _brief_version(brief)
        if detail_cache is not None and version is not None:
            cached = detail_cache.get(identifier)
            if cached is not None and cached[0] == version and now < cached[1]:
                resolved[identifier] = cached[2]
                next_cache[identifier] = cached
                continue
        missing.append((identifier, brief, version))

    def fetch_detail(item: tuple[str, dict, tuple | None]) -> tuple[str, tuple | None, dict]:
        identifier, _brief, version = item
        if monotonic() >= deadline:
            raise OpenApiError("查询店铺在售商品超时，请稍后刷新")
        details = api.post("product/detail", {"product_id": int(identifier)})
        if not isinstance(details, dict) or _product_id(details.get("product_id")) != identifier:
            raise OpenApiError("闲管家商品详情与列表不一致")
        return identifier, version, details

    if len(missing) <= 1 or max_workers <= 1:
        fetched = [fetch_detail(item) for item in missing]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(missing))) as executor:
            fetched = list(executor.map(fetch_detail, missing))

    stored_at = monotonic()
    for identifier, version, details in fetched:
        resolved[identifier] = details
        if detail_cache is not None and version is not None:
            next_cache[identifier] = (version, stored_at + _detail_ttl(identifier), details)

    if detail_cache is not None:
        detail_cache.clear()
        detail_cache.update(next_cache)

    return [(identifier, brief, resolved[identifier]) for identifier, brief in briefs]


def filter_shop_listings(products: list[tuple[str, dict, dict]], shop: str) -> list[dict]:
    rows = []
    for identifier, brief, details in products:
        if _integer(details.get("product_status")) != 22:
            continue
        storefronts = _shops(details)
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
    return rows


def read_active_listings(
    api: OpenApi,
    shop: str,
    *,
    detail_cache: dict[str, tuple[tuple, float, dict]] | None = None,
    max_workers: int = 1,
    deadline_seconds: float = DEADLINE_SECONDS,
) -> list[dict]:
    products = read_merchant_products(
        api,
        detail_cache=detail_cache,
        max_workers=max_workers,
        deadline_seconds=deadline_seconds,
    )
    return filter_shop_listings(products, shop)


class StoreListings:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = Lock()
        self._products: list[tuple[str, dict, dict]] = []
        self._detail_cache: dict[str, tuple[tuple, float, dict]] = {}
        self._expires_at = 0.0

    def _refresh_locked(self) -> None:
        if monotonic() < self._expires_at:
            return
        # Official signatures are sent in query parameters. Keep them out of HTTP logs.
        logger.setLevel(logging.WARNING)
        limits = httpx.Limits(
            max_connections=DETAIL_WORKERS + 4,
            max_keepalive_connections=DETAIL_WORKERS + 4,
        )
        with httpx.Client(
            timeout=self.settings.xgj_open_api_timeout_seconds,
            follow_redirects=False,
            limits=limits,
        ) as client:
            api = OpenApi(client, self.settings, min_interval=STORE_MIN_INTERVAL_SECONDS)
            self._products = read_merchant_products(
                api,
                detail_cache=self._detail_cache,
                max_workers=DETAIL_WORKERS,
                deadline_seconds=DEADLINE_SECONDS,
            )
        self._expires_at = monotonic() + CACHE_SECONDS

    def start_background_warmup(self) -> None:
        if (
            self.settings.app_env != "production"
            or not self.settings.xgj_open_api_read_enabled
            or not self.settings.xgj_open_api_shop.strip()
            or not self.settings.xgj_open_api_app_key.get_secret_value().strip()
            or not self.settings.xgj_open_api_app_secret.get_secret_value().strip()
        ):
            return

        def warm() -> None:
            try:
                with self._lock:
                    self._refresh_locked()
            except Exception:
                pass

        Thread(target=warm, name="xgj-store-warmup", daemon=True).start()

    def page(
        self,
        page: int,
        page_size: int,
        *,
        shop: str | None = None,
        shop_name: str | None = None,
    ) -> dict:
        if not self.settings.xgj_open_api_read_enabled:
            raise OpenApiError("闲管家店铺读取尚未启用")
        default_shop = self.settings.xgj_open_api_shop.strip()
        target = (shop or default_shop).strip()
        if not (
            target
            and self.settings.xgj_open_api_app_key.get_secret_value().strip()
            and self.settings.xgj_open_api_app_secret.get_secret_value().strip()
        ):
            raise OpenApiError("验收环境尚未配置闲管家开放平台凭据")
        with self._lock:
            self._refresh_locked()
            rows = filter_shop_listings(self._products, target)
        start = (page - 1) * page_size
        if shop_name is not None:
            display_name = shop_name.strip() or target
        elif target == default_shop:
            display_name = self.settings.xgj_open_api_shop_name.strip() or target
        else:
            display_name = target
        return {
            "items": rows[start : start + page_size],
            "total": len(rows),
            "shop": display_name,
        }
