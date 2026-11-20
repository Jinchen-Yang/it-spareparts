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
        ("product/list", {"page_no": 1, "page_size": 20, "sale_status": 2}),
        ("product/detail", {"product_id": 41}),
        ("product/detail", {"product_id": 42}),
        ("product/detail", {"product_id": 43}),
        ("product/detail", {"product_id": 44}),
    ]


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
