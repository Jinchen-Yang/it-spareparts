from app.xgj.store import read_active_listings


class StoreStub:
    def __init__(self):
        self.requests = []

    def post(self, endpoint, payload):
        self.requests.append((endpoint, payload))
        if endpoint == "product/list":
            return {
                "count": 4,
                "list": [
                    {"product_id": 41, "price": 400, "stock": 5},
                    {"product_id": 42},
                    {"product_id": 43},
                    {"product_id": 44},
                ],
            }
        product_id = payload["product_id"]
        if product_id == 41:
            return {
                "product_id": 41,
                "product_status": 22,
                "publish_shop": [
                    {"user_name": "other", "item_id": 411, "title": "另一店铺"},
                    {
                        "user_name": "target",
                        "status": 1,
                        "item_id": "9000000000000009",
                        "title": "目标店铺",
                        "images": ["javascript:ignored", "http://img.alicdn.com/sku.png"],
                    },
                ],
            }
        if product_id == 42:
            return {
                "product_id": 42,
                "product_status": 22,
                "publish_shop": [{"user_name": "other", "item_id": 422}],
            }
        if product_id == 44:
            return {
                "product_id": 44,
                "product_status": 22,
                "publish_shop": [
                    {"user_name": "target", "item_id": 441, "status": 2},
                    {"user_name": "other", "item_id": 442, "status": 1},
                ],
            }
        return {
            "product_id": 43,
            "product_status": 31,
            "publish_shop": [{"user_name": "target", "item_id": 433}],
        }


def test_only_reads_current_listings_for_exact_shop():
    provider = StoreStub()
    assert read_active_listings(provider, "target") == [
        {
            "product_id": "41",
            "item_id": "9000000000000009",
            "title": "目标店铺",
            "price": 400,
            "quantity": 5,
            "image_url": "https://img.alicdn.com/sku.png",
        },
    ]
    assert provider.requests == [
        ("product/list", {"page_no": 1, "page_size": 100, "sale_status": 2}),
        ("product/detail", {"product_id": 41}),
        ("product/detail", {"product_id": 42}),
        ("product/detail", {"product_id": 43}),
        ("product/detail", {"product_id": 44}),
    ]


def test_detail_cache_reuses_unchanged_product_versions_across_shops():
    calls = []

    class CachedStub:
        def __init__(self):
            self.version = 100

        def post(self, endpoint, payload):
            calls.append((endpoint, payload))
            if endpoint == "product/list":
                return {
                    "count": 2,
                    "list": [
                        {
                            "product_id": 41,
                            "update_time": 10,
                            "product_status": 22,
                            "price": 400,
                            "stock": 5,
                        },
                        {
                            "product_id": 42,
                            "update_time": self.version,
                            "product_status": 22,
                            "price": 300,
                            "stock": 2,
                        },
                    ],
                }
            pid = payload["product_id"]
            if pid == 41:
                return {
                    "product_id": 41,
                    "product_status": 22,
                    "publish_shop": [
                        {"user_name": "shop-a", "item_id": "9001", "status": 1, "title": "A商品"}
                    ],
                }
            return {
                "product_id": 42,
                "product_status": 22,
                "publish_shop": [
                    {
                        "user_name": "shop-b",
                        "item_id": "9002",
                        "status": 1,
                        "title": f"B-{self.version}",
                    }
                ],
            }

    stub = CachedStub()
    cache = {}
    rows_a = read_active_listings(stub, "shop-a", detail_cache=cache, max_workers=4)
    assert [r["item_id"] for r in rows_a] == ["9001"]
    assert len([c for c in calls if c[0] == "product/detail"]) == 2
    calls.clear()
    rows_b = read_active_listings(stub, "shop-b", detail_cache=cache, max_workers=4)
    assert [r["title"] for r in rows_b] == ["B-100"]
    assert [c for c in calls if c[0] == "product/detail"] == []
    stub.version = 101
    calls.clear()
    rows_b2 = read_active_listings(stub, "shop-b", detail_cache=cache, max_workers=4)
    assert [r["title"] for r in rows_b2] == ["B-101"]
    assert [c for c in calls if c[0] == "product/detail"] == [
        ("product/detail", {"product_id": 42})
    ]


def test_detail_cache_requires_usable_update_time_and_respects_ttl(monkeypatch):
    import app.xgj.store as store_mod

    clock = [1000.0]
    monkeypatch.setattr(store_mod, "monotonic", lambda: clock[0])

    class DynamicPostingStub:
        def __init__(self):
            self.status = 1
            self.update_time = None

        def post(self, endpoint, payload):
            if endpoint == "product/list":
                row = {"product_id": 51, "product_status": 22}
                if self.update_time is not None:
                    row["update_time"] = self.update_time
                return {"count": 1, "list": [row]}
            return {
                "product_id": 51,
                "product_status": 22,
                "publish_shop": [
                    {
                        "user_name": "shop-a",
                        "item_id": "9051",
                        "status": self.status,
                        "title": "动态挂牌",
                    }
                ],
            }

    stub = DynamicPostingStub()
    cache = {}
    assert len(read_active_listings(stub, "shop-a", detail_cache=cache)) == 1
    assert cache == {}
    stub.status = 2
    assert read_active_listings(stub, "shop-a", detail_cache=cache) == []

    stub.status = 1
    stub.update_time = 200
    assert len(read_active_listings(stub, "shop-a", detail_cache=cache)) == 1
    stub.status = 2
    clock[0] += 10.0
    assert len(read_active_listings(stub, "shop-a", detail_cache=cache)) == 1
    clock[0] += 400.0
    assert read_active_listings(stub, "shop-a", detail_cache=cache) == []


def test_provider_total_controls_pagination_when_page_has_fewer_rows():
    class Provider:
        def post(self, endpoint, payload):
            assert endpoint == "product/list"
            return {
                "count": 2,
                "list": [
                    {
                        "product_id": payload["page_no"],
                        "product_status": 22,
                        "publish_shop": [
                            {
                                "user_name": "target",
                                "item_id": payload["page_no"],
                                "status": 1,
                            }
                        ],
                    }
                ],
            }

    rows = read_active_listings(Provider(), "target")
    assert [row["item_id"] for row in rows] == ["1", "2"]


def test_configured_credentials_do_not_allow_reads_with_switch_off(monkeypatch):
    import pytest

    from app.config import Settings
    from app.xgj.open_api import OpenApiError
    from app.xgj.store import StoreListings

    def unexpected_client(*args, **kwargs):
        pytest.fail("关闭读取时不应建立 HTTP 客户端")

    monkeypatch.setattr("app.xgj.store.httpx.Client", unexpected_client)
    settings = Settings(
        xgj_open_api_read_enabled=False,
        xgj_open_api_shop="target",
        xgj_open_api_app_key="fixture-key",
        xgj_open_api_app_secret="fixture-secret",
    )
    with pytest.raises(OpenApiError, match="读取尚未启用"):
        StoreListings(settings).page(1, 20)
