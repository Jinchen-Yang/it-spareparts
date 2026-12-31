"""双档选图、真实可售量、批次回执和开放平台写入保护。"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, Image, User, now_utc
from app.services import warehouse
from app.warehouse_models import WarehouseBinding, WarehouseOffer
from app.xgj.listing_offer import queue_sold_out
from app.xgj.open_worker import process_one
from app.xgj.order_models import StockOrder
from app.xianguanjia_models import XgjPublishJob, XianguanjiaCategory

INVENTORY = "/api/cycle-sell/inventory"
BATCHES = f"{INVENTORY}/batches"
SHOP = "synthetic-shop"


def balance(sku_id, available, version=2):
    reserved = 4 - available
    return warehouse.Balance(
        sku_id=sku_id,
        version=version,
        tracked=False,
        on_hand=4,
        available=available,
        reserved=reserved,
        locations=[{"location": "A", "quantity": 4, "reserved": reserved, "serials": []}],
    )


@pytest.fixture
def stock(request, postgres_settings, postgres_database, users, monkeypatch):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", SHOP)
    monkeypatch.setattr(postgres_settings, "xgj_open_api_image_base", "https://gallery.example")
    monkeypatch.setattr(postgres_settings, "inventree_enabled", True)
    monkeypatch.setattr(postgres_settings, "inventree_backend", "external")
    postgres_database.configure_inventory(postgres_settings)
    admin_id = users["admin"].id
    current = {}
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="BATCH", pn_display="BATCH", summary="绝不能代用的 PN 简介",
            brand="IBM", category_minor="内存", specs={"容量": "16GB"}, created_by=admin_id,
        )
        session.add(pn)
        session.flush()
        session.add(XianguanjiaCategory(category_id=0, channel_cat_id="memory", name="内存"))
        session.add(
            WarehouseBinding(
                pn_id=pn.id,
                tracked=False,
                completed=getattr(request, "param", True),
                created_by=admin_id,
                created_at=now_utc(),
                request_id=uuid4(),
                payload_hash="a" * 64,
            )
        )
        images = [
            Image(
                pn_id=pn.id,
                file_no=i,
                filename=f"{i}.jpg",
                oss_key=f"{i}.jpg",
                width=800,
                height=800,
                bytes=100,
                content_type="image/jpeg",
                sha256=str(i) * 64,
                source="upload",
                is_defect=i == 3,
            )
            for i in (1, 2, 3)
        ]
        session.add_all(images)
        for grade, label, price, indices in [
            ("good", "好件", 1200, [1, 0]),
            ("bad", "坏件", 300, [2]),
        ]:
            sku = SKU(
                pn_id=pn.id,
                grade=grade,
                qty_on_hand=0,
                title=f"{label}标题",
                description=f"{label}专用简介",
                desc_status="confirmed",
            )
            session.add(sku)
            session.flush()
            session.add(
                WarehouseOffer(
                    sku_id=sku.id,
                    price_cents=price,
                    version=1,
                    image_ids=[str(images[i].id) for i in indices],
                    updated_by=admin_id,
                    updated_at=now_utc(),
                )
            )
            current[sku.id] = balance(sku.id, 2)
        warehouse._project(session, [balance(k, 4, version=1) for k in current], creating=True)

    def read_balances(settings, ids):
        return {k: current[k] for k in ids if k in current}

    monkeypatch.setattr(warehouse, "read_balances", read_balances)
    return current


def publish(row, **extra):
    return {
        "sku_id": row["sku_id"],
        "action": "publish",
        "payload": {
            "mode": row["publish_mode"],
            "category_id": "memory",
            "quantity": 2,
            "price": row["price"],
            "content_revision": row["content_revision"],
            "expected_revision": row["listing_revision"],
            **extra,
        },
    }


def test_batch_idempotency_partial_acceptance_and_owner(
    stock, login_client, postgres_database, users
):
    admin = login_client()

    def page(n):
        data = admin.get(INVENTORY, params={"page_size": 1, "page": n}).json()
        assert data["warehouse_enabled"] and data["total"] == 2
        return data["items"][0]

    good, bad = page(1), page(2)
    assert (good["quality"], good["price"], good["stock"], good["on_hand"]) == ("good", 1200, 2, 4)
    assert (bad["title"], bad["listing_description"], bad["price"]) == (
        "BATCH IBM 内存 16GB",
        "BATCH IBM 内存 16GB\n细节详聊。",
        300,
    )
    assert good["listing_description"] == bad["listing_description"]
    assert len(good["images"]) == 2 and len(bad["images"]) == 1
    batch = {"request_id": str(uuid4()), "items": [publish(good), publish(bad, price=-1)]}
    assert (
        login_client("staff")
        .post(BATCHES, json=batch, headers={"X-CSRF-Token": "invalid"})
        .status_code
        == 403
    )
    assert admin.post(BATCHES, json={**batch, "items": [publish(good)] * 2}).status_code == 422
    accepted = admin.post(BATCHES, json=batch)
    assert accepted.status_code == 202, accepted.text
    first, second = accepted.json()["items"]
    assert first["status"] == "queued" and first["job_id"]
    assert second["status"] == "rejected" and second["error"] and not second["job_id"]
    assert admin.post(BATCHES, json=batch).json() == accepted.json()
    assert admin.post(BATCHES, json={**batch, "items": [publish(good)]}).status_code == 409
    detail = f"{BATCHES}/{batch['request_id']}"
    assert login_client("staff").get(BATCHES).json() == {"items": []}
    assert login_client("staff").get(detail).status_code == 404
    with postgres_database.sessions.begin() as session:
        job = session.scalars(select(XgjPublishJob)).one()
        assert job.request["image_keys"] == ["2.jpg", "1.jpg"]
        job.status = "failed"
        job.result = {"needs_review": True}
        job.error = "需人工核对"
        session.add(
            User(
                username="another",
                display_name="另一位管理员",
                role="admin",
                password_hash=users["admin"].password_hash,
            )
        )
    updated = admin.get(detail).json()
    assert updated["items"][0]["status"] == "needs_review"
    assert admin.get(BATCHES).json()["items"] == [updated]
    other = login_client("another")
    assert other.get(detail).status_code == 404
    assert other.get(BATCHES).json()["items"] == []


@pytest.mark.parametrize("stock", [False], indirect=True)
def test_publication_requires_local_binding_latest_stock_and_valid_photos(
    stock, login_client, postgres_database, postgres_settings, monkeypatch
):
    monkeypatch.setattr(postgres_settings, "xgj_auto_stock_cap_enabled", True)
    admin = login_client()

    def good():
        return admin.get(INVENTORY).json()["items"][0]

    original = good()
    sku = UUID(original["sku_id"])
    path = f"{INVENTORY}/{sku}/publish"
    payload = publish(original)["payload"]
    assert good()["stock_known"] is False
    assert admin.post(path, json=payload).status_code == 503
    with postgres_database.sessions.begin() as session:
        session.get(WarehouseBinding, UUID(original["pn_id"])).completed = True
    payload = publish(good())["payload"]
    assert admin.post(path, json={**payload, "quantity": 3}).status_code == 409
    stock[sku] = balance(sku, 4, version=0)
    assert not good()["stock_known"]
    stock[sku] = balance(sku, 0, version=3)
    assert good()["stock_known"] and good()["stock"] == 0 and good()["publish_blocked"]
    stock[sku] = balance(sku, 2, version=4)
    assert admin.post(path, json=payload).status_code == 409
    with postgres_database.sessions.begin() as session:
        session.get(SKU, sku).desc_status = "ai_filled"
    described = good()
    assert not described["publish_blocked"]
    assert described["listing_description"] == "BATCH IBM 内存 16GB\n细节详聊。"
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, UUID(original["pn_id"]))
        pn.category_minor, pn.specs = "", {}
    minimal = good()
    assert not minimal["publish_blocked"]
    assert minimal["title"] == minimal["listing_description"] == "BATCH"
    assert admin.post(path, json=publish(described)["payload"]).status_code == 409
    with postgres_database.sessions.begin() as session:
        item = session.get(SKU, sku)
        item.desc_status = "confirmed"
        session.get(PN, item.pn_id).category_minor = "内存"
        item.description = ""
    assert good()["listing_description"] == "BATCH" and not good()["publish_blocked"]
    with postgres_database.sessions.begin() as session:
        session.get(SKU, sku).description = "核实好件文案"
        session.get(Image, UUID(original["images"][0]["id"])).is_defect = True
    assert good()["images"] == [] and good()["publish_blocked"]
    with postgres_database.sessions.begin() as session:
        session.get(WarehouseOffer, sku).image_ids = []
    assert good()["images"] == [original["images"][1]]
    assert not good()["publish_blocked"]

    def offline(*args):
        raise warehouse.WarehouseError(503, "unavailable", "离线")

    monkeypatch.setattr(warehouse, "read_balances", offline)
    assert good()["stock_known"] is False
    assert admin.post(path, json=payload).status_code == 503
    # 即使临时关掉接管开关，也不可用余额投影中的在手量发帖。
    monkeypatch.setattr(postgres_settings, "inventree_enabled", False)
    postgres_database.configure_inventory(postgres_settings)
    assert good()["stock_known"] is False
    payload.pop("content_revision")
    assert admin.post(path, json=payload).status_code == 409


class Store:
    def __init__(self):
        self.calls = []
        self.detail = {}

    def post(self, endpoint, payload):
        self.calls.append((endpoint, payload))
        if endpoint == "product/create":
            self.detail = {**payload, "product_id": 123, "product_status": 21}
            return {"product_id": 123}
        assert payload["product_id"] == 123
        if endpoint == "product/detail":
            return self.detail
        if endpoint == "product/publish":
            self.detail["product_status"] = 22
            self.detail["publish_shop"][0].update(status=1, item_id=234)
        elif endpoint == "product/downShelf":
            self.detail["product_status"] = 31
        elif endpoint == "product/edit/stock":
            self.detail["stock"] = payload["stock"]
        else:
            pytest.fail(f"意外调用 {endpoint}")
        return {}


def make_due(sessions, job_id):
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.available_at = job.locked_until = now_utc() - timedelta(seconds=1)


def test_pn_only_batch_uses_manual_price_and_gallery_through_readback(
    stock, login_client, postgres_database, postgres_settings
):
    sessions = postgres_database.sessions
    with sessions.begin() as session:
        pn = session.scalars(select(PN)).one()
        pn.category_minor, pn.specs = "", {}
        sku = session.scalar(select(SKU).where(SKU.grade == "bad"))
        sku.desc_status = "pending"
        session.get(WarehouseOffer, sku.id).price_cents = None
        session.add(XianguanjiaCategory(category_id=0, channel_cat_id="parts", name="电脑配件"))
    admin = login_client()
    row = admin.get(INVENTORY).json()["items"][1]
    assert row["title"] == row["listing_description"] == "BATCH"
    assert row["price"] is None and not row["publish_blocked"]
    assert row["category_id"] == "parts"
    item = publish(row, price=2865, category_id=row["category_id"])
    batch = {"request_id": str(uuid4()), "items": [item]}
    (accepted,) = admin.post(BATCHES, json=batch).json()["items"]
    assert accepted["status"] == "queued"
    job_id = UUID(accepted["job_id"])
    store = Store()
    assert process_one(sessions, store, postgres_settings) == job_id
    assert store.detail["price"] == 2865 and store.detail["channel_cat_id"] == "parts"
    shop = store.detail["publish_shop"][0]
    assert shop["title"] == shop["content"] == "BATCH"
    assert shop["images"] == ["https://gallery.example/3.jpg"]
    make_due(sessions, job_id)
    assert process_one(sessions, store, postgres_settings) == job_id
    assert admin.get(f"{BATCHES}/{batch['request_id']}").json()["items"][0]["status"] == "done"


def test_batch_rechecks_before_create_and_clamps_after_publish(
    stock, login_client, postgres_database, postgres_settings, monkeypatch
):
    monkeypatch.setattr(postgres_settings, "xgj_auto_stock_cap_enabled", True)
    sessions = postgres_database.sessions
    admin = login_client()
    good, bad = admin.get(INVENTORY).json()["items"]
    batch = {"request_id": str(uuid4()), "items": [publish(good), publish(bad)]}
    accepted = admin.post(BATCHES, json=batch).json()
    first, second = accepted["items"]
    good_id, bad_id = UUID(good["sku_id"]), UUID(bad["sku_id"])
    with sessions.begin() as session:
        session.get(WarehouseOffer, good_id).price_cents = 1400

    store = Store()

    def work():
        return process_one(sessions, store, postgres_settings)

    assert {work(), work()} == {UUID(first["job_id"]), UUID(second["job_id"])}
    assert [path for path, _ in store.calls] == [
        "product/create",
        "product/detail",
        "product/publish",
    ]
    created = store.calls[0][1]
    assert created["price"] == 300 and created["stock"] == 2
    shop = created["publish_shop"][0]
    assert (shop["title"], shop["content"], shop["images"]) == (
        "BATCH IBM 内存 16GB",
        "BATCH IBM 内存 16GB\n细节详聊。",
        ["https://gallery.example/3.jpg"],
    )
    pending = admin.get(f"{BATCHES}/{batch['request_id']}").json()["items"][1]
    assert pending["status"] == "running" and pending["awaiting_readback"]
    stock[bad_id] = balance(bad_id, 0, version=3)
    store.detail["stock"] = 0
    make_due(sessions, UUID(second["job_id"]))
    assert work() == UUID(second["job_id"])
    failed, done = admin.post(BATCHES, json=batch).json()["items"]
    assert failed["status"] == "failed" and "已变化" in failed["error"]
    assert done["status"] == "done"
    # 上架结果回读前已售罄，无需再等待定时任务。
    with sessions.begin() as session:
        delist = session.scalars(
            select(XgjPublishJob).where(XgjPublishJob.action == "delist")
        ).one()
        assert delist.status == "queued" and delist.request["warehouse_limit"] == 0
        assert not queue_sold_out(session, bad_id, SHOP)
    assert work() == delist.id and store.calls[-1][0] == "product/downShelf"
    make_due(sessions, delist.id)
    assert work() == delist.id
    with sessions() as session:
        listing = session.get(CycleSellListing, delist.listing_id)
        assert listing.publish_status == "offline"
    assert work() is None

    # 补货后人工确认，复用原先售罄的挂牌，不重新建品。
    stock[bad_id] = balance(bad_id, 2, version=4)
    row = admin.get(INVENTORY).json()["items"][1]
    assert row["quantity"] == 0 and row["publish_mode"] == "relist"
    relist = admin.post(f"{INVENTORY}/{bad_id}/publish", json=publish(row)["payload"])
    job_id = UUID(relist.json()["job_id"])
    assert work() == job_id and store.calls[-1][0] == "product/edit/stock"
    make_due(sessions, job_id)
    assert work() == job_id and store.calls[-1][0] == "product/publish"
    make_due(sessions, job_id)
    assert work() == job_id
    assert admin.get(INVENTORY).json()["items"][1]["state"] == "published"
    assert [path for path, _ in store.calls].count("product/create") == 1


def test_stock_decrease_never_auto_increases_or_edits_remote_price(
    stock, login_client, postgres_database, postgres_settings, monkeypatch
):
    monkeypatch.setattr(postgres_settings, "xgj_auto_stock_cap_enabled", True)
    sessions = postgres_database.sessions
    admin = login_client()
    good = admin.get(INVENTORY).json()["items"][0]
    sku_id = UUID(good["sku_id"])
    path = f"{INVENTORY}/{sku_id}/publish"
    response = admin.post(path, json=publish(good)["payload"])
    job_id = UUID(response.json()["job_id"])
    store = Store()

    def work():
        return process_one(sessions, store, postgres_settings)

    assert work() == job_id
    make_due(sessions, job_id)
    assert work() == job_id
    stock[sku_id] = balance(sku_id, 1, version=3)
    with sessions.begin() as session:
        assert not queue_sold_out(session, sku_id, "another-shop", 1)
        assert not queue_sold_out(session, sku_id, SHOP, 4)
        reduce_id = queue_sold_out(session, sku_id, SHOP, 1)
        assert reduce_id
    assert work() == reduce_id
    assert store.calls[-1] == ("product/edit/stock", {"product_id": 123, "stock": 1})
    make_due(sessions, reduce_id)
    assert work() == reduce_id
    with sessions.begin() as session:
        assert not queue_sold_out(session, sku_id, SHOP, 1)
        assert not queue_sold_out(session, sku_id, SHOP, 2)
        delist_id = queue_sold_out(session, sku_id, SHOP, 0)
    # 错过零余额后库存已补入，不再按旧结果发起下架。
    assert work() == delist_id and store.calls[-1][0] == "product/detail"
    row = admin.get(INVENTORY).json()["items"][0]
    assert (row["state"], row["quantity"], row["price"]) == ("published", 1, 1200)
    store.detail["price"] = 1099
    changed = admin.post(path, json=publish(row, price=1499, quantity=1)["payload"])
    assert work() == UUID(changed.json()["job_id"])
    assert store.calls[-1][0] == "product/detail"
    assert "售价已变化" in admin.get(INVENTORY).json()["items"][0]["error"]


def test_stock_can_be_lost_after_create_before_publish(
    stock, login_client, postgres_database, postgres_settings, monkeypatch
):
    monkeypatch.setattr(postgres_settings, "xgj_auto_stock_cap_enabled", True)
    sessions = postgres_database.sessions
    admin = login_client()
    good = admin.get(INVENTORY).json()["items"][0]
    sku_id = UUID(good["sku_id"])
    path = f"{INVENTORY}/{sku_id}/publish"
    response = admin.post(path, json=publish(good)["payload"])
    job_id = UUID(response.json()["job_id"])

    class Reserved(Store):
        def post(self, endpoint, payload):
            result = super().post(endpoint, payload)
            if endpoint == "product/create":
                stock[sku_id] = balance(sku_id, 0, version=3)
            return result

    store = Reserved()
    assert process_one(sessions, store, postgres_settings) == job_id
    assert [path for path, _ in store.calls] == ["product/create", "product/detail"]
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed" and "库存不足" in job.error
        listing = session.get(CycleSellListing, job.listing_id)
        assert listing.publish_status == "draft" and listing.external_listing_id == "123"

    # 库存恢复后只允许核对原草稿。外部更改简介，不允许替换库存或发布。
    stock[sku_id] = balance(sku_id, 2, version=4)
    store.detail["publish_shop"][0]["content"] = "外部修改后的简介"
    draft = admin.get(INVENTORY).json()["items"][0]
    assert draft["publish_mode"] == "relist"
    retry = admin.post(path, json=publish(draft, price=1400)["payload"])
    assert process_one(sessions, store, postgres_settings) == UUID(retry.json()["job_id"])
    assert [path for path, _ in store.calls] == [
        "product/create",
        "product/detail",
        "product/detail",
    ]
    assert "简介已变化" in admin.get(INVENTORY).json()["items"][0]["error"]


def test_order_shortage_blocks_queued_and_new_listings(
    stock, login_client, postgres_database, postgres_settings, monkeypatch
):
    monkeypatch.setattr(postgres_settings, "xgj_auto_stock_cap_enabled", True)
    sessions = postgres_database.sessions
    admin = login_client()
    good, bad = admin.get(INVENTORY).json()["items"]
    batch = {"request_id": str(uuid4()), "items": [publish(good)]}
    queued = admin.post(BATCHES, json=batch).json()["items"][0]
    with sessions.begin() as session:
        session.add(
            StockOrder(
                shop=SHOP,
                order_no="10",
                notice_time=1,
                notice_status=20,
                notice_refund=0,
                sku_id=UUID(good["sku_id"]),
                shortage=True,
                quantity=5,
            )
        )
    store = Store()
    assert process_one(sessions, store, postgres_settings) == UUID(queued["job_id"])
    assert store.calls == []
    blocked, allowed = admin.get(INVENTORY).json()["items"]
    assert "缺货订单" in blocked["publish_blocked"] and not allowed["publish_blocked"]
    new = {"request_id": str(uuid4()), "items": [publish(blocked), publish(bad)]}
    rejected, success = admin.post(BATCHES, json=new).json()["items"]
    assert rejected["status"] == "rejected" and "缺货订单" in rejected["error"]
    assert success["status"] == "queued"
    assert process_one(sessions, store, postgres_settings) == UUID(success["job_id"])
    make_due(sessions, UUID(success["job_id"]))
    assert process_one(sessions, store, postgres_settings) == UUID(success["job_id"])
    published = admin.get(INVENTORY).json()["items"][1]
    assert published["state"] == "published"
    delist = {
        "sku_id": published["sku_id"],
        "action": "delist",
        "payload": {"expected_revision": published["listing_revision"]},
    }
    request = {"request_id": str(uuid4()), "items": [delist, publish(good, category_id="ab\x00cd")]}
    accepted, invalid = admin.post(BATCHES, json=request).json()["items"]
    assert accepted["status"] == "queued" and invalid["status"] == "rejected"
    down = UUID(accepted["job_id"])
    assert process_one(sessions, store, postgres_settings) == down
    make_due(sessions, down)
    assert process_one(sessions, store, postgres_settings) == down
    assert admin.get(INVENTORY).json()["items"][1]["state"] == "offline"


def test_batch_allows_same_sku_across_two_shops_and_oversell_by_default(
    stock, login_client, postgres_database, postgres_settings
):
    from app.xianguanjia_models import XianguanjiaAuthorization

    import time

    with postgres_database.sessions.begin() as session:
        session.add(
            XianguanjiaAuthorization(
                authorize_id=901,
                shop_login="shop-b",
                shop_name="二店",
                identity_digest="f" * 64,
                valid_until=int(time.time()) + 3600,
                status="active",
            )
        )
    admin = login_client()
    good = admin.get(INVENTORY).json()["items"][0]
    sku_id = UUID(good["sku_id"])
    stock[sku_id] = balance(sku_id, 0, version=3)
    with postgres_database.sessions.begin() as session:
        session.add(
            StockOrder(
                shop=SHOP,
                order_no="shortage-1",
                notice_time=1,
                notice_status=20,
                notice_refund=0,
                sku_id=sku_id,
                shortage=True,
                quantity=5,
            )
        )
    row = admin.get(INVENTORY).json()["items"][0]
    assert row["stock"] == 0 and not row["publish_blocked"]
    item_a = publish(row, shop=SHOP, quantity=3)
    item_b = publish(row, shop="shop-b", quantity=2)
    dup = {"request_id": str(uuid4()), "items": [item_a, item_a]}
    assert admin.post(BATCHES, json=dup).status_code == 422
    # 省略/null shop 与显式默认店铺 SHOP 归一化后应判定重复并返回 422
    item_default_null = publish(row, shop=None, quantity=2)
    dup_default = {"request_id": str(uuid4()), "items": [item_default_null, item_a]}
    assert admin.post(BATCHES, json=dup_default).status_code == 422
    batch = {"request_id": str(uuid4()), "items": [item_a, item_b]}
    res = admin.post(BATCHES, json=batch)
    assert res.status_code == 202, res.text
    first, second = res.json()["items"]
    assert (first["shop"], first["status"]) == (SHOP, "queued")
    assert (second["shop"], second["status"]) == ("shop-b", "queued")
    assert first["job_id"] != second["job_id"]


def test_staff_sees_warehouse_price_separate_from_current_listing(stock, login_client):
    employee = login_client("staff")
    good, bad = employee.get(INVENTORY).json()["items"]
    batch = {"request_id": str(uuid4()), "items": [publish(good, price=4500)]}
    result = employee.post(BATCHES, json=batch)
    assert result.status_code == 202 and result.json()["items"][0]["status"] == "queued"
    good, bad = employee.get(INVENTORY).json()["items"]
    assert good["price"] == 4500
    assert good["default_price_cents"] == 1200
    assert bad["default_price_cents"] == 300
