"""本机 PostgreSQL 实际过账，外部服务只接受合成测试数据。"""

from time import time
from uuid import UUID, uuid4

import pytest
from test_xgj_inventory import INVENTORY_PATH, _seed_inventory
from test_xgj_open_worker import make_job_due, provider_settings

from app.models import SKU
from app.warehouse_models import WarehouseSku
from app.xgj import open_worker, order_worker
from app.xgj.order_inbox import Notice, enqueue
from app.xianguanjia_models import XgjPublishJob


@pytest.mark.postgres
def test_local_receipt_to_secondary_shop_sale_and_price(
    postgres_settings, postgres_database, login_client, users, monkeypatch
):
    settings = postgres_settings
    for key, value in provider_settings().__dict__.items():
        if key.startswith("xgj_open_api_"):
            setattr(settings, key, value)
    now = int(time()) - 10
    seller = "second"
    settings.xgj_open_api_read_enabled = True
    settings.xgj_order_sync_enabled = True
    settings.xgj_order_sync_since = now - 100
    sku_id = _seed_inventory(postgres_database, users)
    sessions = postgres_database.sessions
    with sessions.begin() as db:
        sku = db.get(SKU, sku_id)
        sku.qty_on_hand = 0
        sku.title = "坏件 · TEST-PN"
        sku.description = "本商品按坏件出售，具体故障未知"
        db.add(SKU(pn_id=sku.pn_id, grade="bad"))
    settings.inventree_enabled = True
    postgres_database.configure_inventory(settings)
    client = login_client()
    receipt = dict(
        request_id=str(uuid4()),
        notes="合成收货单",
        lines=[dict(pn="TEST-PN", grade="good", location="A1", quantity=2, serials=["S1", "S2"])],
    )
    for replayed in (False, True):
        received = client.post("/api/warehouse/receipts", json=receipt)
        assert received.status_code == 200, received.text
        assert received.json()["replayed"] is replayed

    class Provider:
        listing = None
        published = False

        def post(self, endpoint, payload):
            if endpoint == "user/authorize/list":
                return {
                    "list": [
                        dict(
                            authorize_id=i,
                            user_identity=str(i),
                            user_name=name,
                            shop_name=name,
                            authorize_expires=now + 3600,
                            valid_end_time=now + 4000,
                            is_valid=True,
                        )
                        for i, name in enumerate(("test-shop", seller), start=1)
                    ]
                }
            if endpoint == "product/create":
                assert not self.listing
                (shop,) = payload["publish_shop"]
                assert shop["user_name"] == seller
                assert shop["title"] == "TEST-PN 内存"
                assert shop["content"] == "TEST-PN 内存\n细节详聊。"
                assert payload["stock"] == 2 and payload["channel_cat_id"] == "memory"
                self.listing = payload
                return {"product_id": 42, "product_status": 21}
            if endpoint == "product/detail":
                assert payload == {"product_id": 42}
                return {
                    **self.listing,
                    "product_id": 42,
                    "product_status": 22 if self.published else 21,
                    "publish_status": 3,
                    "publish_shop": [
                        {
                            **self.listing["publish_shop"][0],
                            "item_id": 99,
                            "status": int(self.published),
                        }
                    ],
                }
            if endpoint == "product/publish":
                assert payload == {"product_id": 42, "user_name": [seller]}
                self.published = True
                return {}
            assert endpoint == "order/detail" and payload == {"order_no": "12345"}
            return dict(
                order_no="12345",
                seller_name=seller,
                order_type=1,
                order_status=22,
                refund_status=0,
                order_time=now,
                update_time=now + 1,
                pay_time=now,
                consign_time=now + 1,
                goods=dict(outer_id=str(sku_id), product_id=42, item_id=99, quantity=1, price=6500),
                pay_amount=7000,
                total_amount=7000,
                refund_amount=0,
                express_fee=500,
            )

    provider = Provider()
    monkeypatch.setattr("app.api.xgj_shops.OpenApi", lambda *_: provider)
    assert client.post("/api/cycle-sell/shops/sync").status_code == 200
    assert client.post("/api/cycle-sell/shops/2/enable").status_code == 200

    def item():
        return next(
            x for x in client.get(INVENTORY_PATH).json()["items"] if x["sku_id"] == str(sku_id)
        )

    row = item()
    assert row["stock"] == 2 and row["category_id"] == "memory"
    batch = dict(
        request_id=str(uuid4()),
        items=[
            dict(
                sku_id=str(sku_id),
                action="publish",
                payload=dict(
                    shop=seller,
                    mode="create",
                    price=7200,
                    quantity=2,
                    expected_revision=None,
                    content_revision=row["content_revision"],
                ),
            )
        ],
    )
    submitted = client.post(INVENTORY_PATH + "/batches", json=batch)
    assert submitted.status_code == 202, submitted.text
    line = submitted.json()["items"][0]
    assert line["status"] == "queued", line
    job_id = UUID(line["job_id"])
    for _ in range(4):
        make_job_due(sessions, job_id)
        open_worker.process_one(sessions, provider, settings)
        with sessions() as db:
            if db.get(XgjPublishJob, job_id).status == "done":
                break
    assert item()["state"] == "published"
    with sessions.begin() as db:
        enqueue(
            db,
            settings.xgj_open_api_shop,
            Notice(order_no="12345", order_status=12, refund_status=0, modify_time=now),
        )
    for _ in range(7):
        if not order_worker.process_one(sessions, provider, settings):
            break
    (sale,) = client.get("/api/xgj/orders?sold_only=true").json()["items"]
    assert sale["shop"] == seller and sale["stock_status"] == "shipped"
    assert sale["unit_price_cents"] == 6500 and sale["paid_cents"] == 7000
    row = item()
    assert row["last_sale_price_cents"] == 6500 and row["price"] == 7200
    with sessions() as db:
        assert db.get(WarehouseSku, sku_id).available == db.get(SKU, sku_id).qty_on_hand == 1
