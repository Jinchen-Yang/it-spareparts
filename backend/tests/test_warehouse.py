"""仓库接入边界。默认走隔离库与合成回执，可显式连接回环的一次性 InvenTree。"""

import os
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import AnyHttpUrl, SecretStr

from app.models import PN, SKU, Image, now_utc
from app.services import warehouse as stock
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.warehouse_worker import reconcile

pytestmark = pytest.mark.postgres
BASE = "/api/warehouse"


@pytest.fixture
def product(postgres_database, users):
    ident = f"DEMO-{uuid4().hex[:10]}"
    with postgres_database.sessions.begin() as db:
        pn = PN(
            pn_display=ident,
            pn_norm=ident,
            created_by=users["admin"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        db.add(pn)
        db.flush()
        return pn


@pytest.fixture
def managed(postgres_settings):
    postgres_settings.inventree_enabled = True
    postgres_settings.inventree_url = AnyHttpUrl("http://inventree:8000")
    postgres_settings.inventree_token = SecretStr("a" * 48)
    return postgres_settings


def binding(product, tracked=False, opening=None):
    return {
        "request_id": str(uuid4()),
        "pn_id": str(product.id),
        "tracked": tracked,
        "opening": opening or [],
    }


def qty(sku, n=0, v=0):
    return dict(
        sku_id=str(sku.id),
        tracked=False,
        version=v,
        on_hand=n,
        reserved=0,
        available=n,
        locations=[dict(location="A01", quantity=n, reserved=0, serials=[])] if n else [],
    )


def install(monkeypatch, handler):
    real = httpx.Client

    def request(req):
        assert req.headers["Authorization"] == "Bearer " + "a" * 48
        assert req.url.host == "inventree"
        return handler(req)

    monkeypatch.setattr(
        stock.httpx, "Client", lambda **kw: real(**kw, transport=httpx.MockTransport(request))
    )


def test_disabled_and_permissions(product, login_client):
    user = login_client("staff")
    admin = login_client()
    assert user.get(BASE + "/skus").status_code == 403
    assert user.post(BASE + "/bind", json=binding(product)).status_code == 403
    assert admin.get(BASE + "/skus").json()["enabled"] is False
    assert admin.post(BASE + "/bind", json=binding(product)).status_code == 409


def test_bind_timeout_recovery_and_stale_projections(
    managed,
    product,
    postgres_database,
    login_client,
    monkeypatch,
):
    import json

    requests = []
    admin = login_client()
    assert admin.get("/api/auth/me").json()["user"]["inventree_enabled"]
    rows = [qty(sku) for sku in product.skus]

    def send(req):
        if req.url.path != "/v1/bind":
            raise httpx.ReadTimeout("failed")
        requests.append(json.loads(req.content))
        if len(requests) == 1:
            raise httpx.ReadTimeout("failed")
        return httpx.Response(200, json={"balances": rows})

    install(monkeypatch, send)
    first = binding(product)
    assert admin.post(BASE + "/bind", json=first).status_code == 503
    assert admin.get(BASE + "/skus").json()["items"][0]["binding_pending"]
    assert admin.post(BASE + "/bind", json=binding(product, True)).status_code == 409
    r = admin.post(BASE + "/bind", json=binding(product))
    assert r.status_code == 200, r.text
    assert requests[0] == requests[1]
    assert {x["grade"] for x in r.json()["skus"]} == {"good", "bad"}
    good = product.skus[0]
    latest = stock.Balance.model_validate(qty(good, 11, 2))
    stock.project_balances(postgres_database.sessions, [latest])
    stock.project_balances(
        postgres_database.sessions, [stock.Balance.model_validate(qty(good, 5, 1))]
    )
    with postgres_database.sessions() as db:
        assert db.get(WarehouseBinding, product.id).completed
        assert db.get(SKU, good.id).qty_on_hand == 11
        assert db.get(WarehouseSku, good.id).version == 2
    data = admin.get(BASE + "/skus", params={"search": product.pn_display}).json()
    assert data["total"] == 1
    assert data["items"][0]["tracked"] is False
    assert all(sku["balance"] is None for sku in data["items"][0]["skus"])


def test_warehouse_input_and_two_independent_offers(
    managed,
    product,
    postgres_database,
    login_client,
    monkeypatch,
):
    admin = login_client()
    staff = login_client("staff")
    install(monkeypatch, lambda _: httpx.Response(200, json={"balances": []}))
    with monkeypatch.context() as patch:
        patch.setattr(managed, "inventree_token", SecretStr(""))
        assert admin.post(BASE + "/bind", json=binding(product)).status_code == 503
    good, bad = product.skus
    with postgres_database.sessions.begin() as db:
        assert db.get(WarehouseBinding, product.id) is None
        image = Image(
            pn_id=product.id,
            file_no=1,
            filename="example.png",
            oss_key="demo/obj",
            width=100,
            height=100,
            bytes=100,
            content_type="image/png",
            sha256="1" * 64,
            source="upload",
            is_defect=True,
        )
        db.add(image)
    result = {"price_cents": 1100, "image_ids": [str(image.id)], "expected_version": 0}
    url = f"{BASE}/skus/{good.id}/offer"
    assert staff.put(url, json=result).status_code == 403
    assert admin.put(url, json=result).status_code == 422
    assert admin.put(f"{BASE}/skus/{bad.id}/offer", json=result).status_code == 200
    result.update(price_cents=8800, image_ids=[])
    assert admin.put(url, json=result).json()["offer_version"] == 1
    assert admin.put(url, json=result).status_code == 409
    p = admin.get(BASE + "/skus").json()["items"][0]
    assert {s["grade"]: s["price_cents"] for s in p["skus"]} == {"good": 8800, "bad": 1100}
    for action in ("issue", "count", "ship", "reserve", "regrade", "transfer"):
        payload = dict(
            request_id=str(uuid4()),
            sku_id=str(good.id),
            action=action,
            quantity=1.5,
            expected_version=0,
            location="A01",
            notes="测试",
        )
        assert admin.post(BASE + "/commands", json=payload).status_code == 422
        if action in ("ship", "reserve"):
            assert admin.post(BASE + "/commands", json=payload | {"quantity": 1}).status_code == 422


def test_warehouse_preview_images(managed, product, postgres_database, login_client, monkeypatch):
    admin = login_client()
    install(monkeypatch, lambda _: httpx.Response(200, json={"balances": []}))

    def rows():
        item = admin.get(BASE + "/skus").json()["items"][0]
        return {sku["grade"]: sku for sku in item["skus"]}

    assert all(not sku["preview_images"] for sku in rows().values())
    with postgres_database.sessions.begin() as db:
        images = [
            Image(
                pn_id=product.id,
                file_no=i,
                sort_order=i,
                filename=f"{i}.png",
                oss_key=f"demo/{i}.png",
                width=100,
                height=100,
                bytes=100,
                content_type="image/png",
                sha256=f"{i:064x}",
                source="upload",
                is_defect=i == 1,
                has_foreign_watermark=i == 2,
                status="candidate" if i == 3 else "gallery",
                deleted_at=now_utc() if i == 4 else None,
            )
            for i in range(1, 15)
        ]
        db.add_all(images)
    previews = [
        {"id": str(img.id), "url": f"/api/cycle-sell/inventory/images/{img.id}"} for img in images
    ]
    auto = rows()
    assert auto["good"]["preview_images"] == previews[4:13]
    assert auto["bad"]["preview_images"] == previews[:1] + previews[4:12]
    assert auto["good"]["image_ids"] == auto["bad"]["image_ids"] == []

    selected = [previews[-1], previews[0]]
    ids = [p["id"] for p in selected]
    url = f"{BASE}/skus/{auto['bad']['sku_id']}/offer"
    payload = {"price_cents": 1234, "image_ids": ids, "expected_version": 0}
    assert admin.put(url, json=payload).status_code == 200
    assert rows()["bad"]["preview_images"] == selected
    with postgres_database.sessions.begin() as db:
        db.get(Image, images[-1].id).deleted_at = now_utc()
    # 手选封面失效，保留原选图供核对，不能用剩余图片或自动选图替代。
    current = rows()
    assert current["bad"]["image_ids"] == ids
    assert current["bad"]["preview_images"] == []
    assert current["good"]["preview_images"] == auto["good"]["preview_images"]


def test_closed_on_invalid_service_data(managed, product, monkeypatch):
    sku, other = product.skus
    for row in (qty(sku, 1) | {"available": 2}, qty(other, 1), qty(sku, 1) | {"available": True}):
        with monkeypatch.context() as patch:
            install(patch, lambda _, row=row: httpx.Response(200, json={"balances": [row]}))
            with pytest.raises(stock.WarehouseError) as e:
                stock.read_balances(managed, [sku.id])
            assert e.value.code == "invalid_response"


@pytest.mark.skipif(not os.getenv("TEST_STOCK_LOOPBACK"), reason="仅连接专用的一次性仓库")
@pytest.mark.parametrize("tracked", [True, False])
def test_stock_loopback(managed, product, login_client, postgres_database, tracked, monkeypatch):
    """InvenTree 测试容器中会保留合成 SKU。严禁连接日常开发仓库或生产系统。"""
    managed.inventree_url = AnyHttpUrl(os.environ["INVENTREE_URL"])
    assert managed.inventree_url.host == "127.0.0.1" and managed.app_env == "test"
    managed.inventree_token = SecretStr(os.environ["INVENTREE_TOKEN"])
    admin = login_client()
    good, bad = product.skus
    # 模拟切换前的已核收数量。只在旧写入会话中构造期初。
    with postgres_database.sessions(info={"inventree_enabled": False}) as db:
        db.get(SKU, good.id).qty_on_hand = 3
        db.commit()
    serials = ["1001", "1002", "1003"] if tracked else []
    opening = [dict(sku_id=str(good.id), quantity=3, location="A01", serials=serials)]
    assert admin.post(BASE + "/bind", json=binding(product, tracked)).status_code == 409
    body = binding(product, tracked, opening)
    if tracked:
        # 真实仓库已提交，故意丢掉第一次回包。后台必须按原单查证，不能再发入库。
        original = stock._post

        def lost_ack(settings, path, data, schema):
            assert path == "bind"
            original(settings, path, data, schema)
            raise stock.WarehouseError(503, "unavailable", "模拟丢包")

        with monkeypatch.context() as patch:
            patch.setattr(stock, "_post", lost_ack)
            assert admin.post(BASE + "/bind", json=body).status_code == 503
        with monkeypatch.context() as patch:
            patch.setattr("app.warehouse_worker.now_utc", lambda: now_utc() + timedelta(minutes=2))
            assert reconcile(postgres_database.sessions, managed)["unknown"] == 0
        with postgres_database.sessions() as db:
            assert db.get(WarehouseBinding, product.id).completed
            assert db.get(WarehouseSku, good.id).on_hand == 3
    for _ in range(2):
        response = admin.post(BASE + "/bind", json=body)
        assert response.status_code == 200, response.text

    def view():
        response = admin.get(BASE + "/skus", params={"search": product.pn_display})
        assert response.status_code == 200, response.text
        rows = response.json()["items"][0]["skus"]
        assert len(rows) == 2
        for row in rows:
            assert row["balance"]["on_hand"] == row["qty_on_hand"]
        return {row["grade"]: row["balance"] for row in rows}

    old = view()["good"]
    assert old["on_hand"] == 3 and old["tracked"] is tracked
    issue = dict(
        sku_id=str(good.id),
        location="A01",
        notes="测试单",
        action="issue",
        request_id=str(uuid4()),
        quantity=9,
        expected_version=old["version"],
        serials=[],
    )
    res = admin.post(BASE + "/commands", json=issue)
    assert res.status_code == (422 if tracked else 409), res.text
    assert view()["good"]["on_hand"] == 3
    change = issue | dict(
        action="regrade", quantity=1, request_id=str(uuid4()), serials=serials[:1]
    )
    for replayed in (False, True):
        r = admin.post(BASE + "/commands", json=change)
        assert r.status_code == 200, r.text
        assert r.json()["replayed"] is replayed
    latest = view()
    assert latest["good"]["on_hand"] == 2 and latest["bad"]["on_hand"] == 1
    stale = change | dict(request_id=str(uuid4()))
    assert admin.post(BASE + "/commands", json=stale).status_code == 409
    transfer = stale | dict(
        sku_id=str(bad.id),
        action="transfer",
        destination="HOLD",
        expected_version=latest["bad"]["version"],
    )
    r = admin.post(BASE + "/commands", json=transfer)
    assert r.status_code == 200, r.text
    assert view()["bad"]["available"] == 0
    for order_action in ("reserve", "ship"):
        version = view()["good"]["version"]
        stock.execute_command(
            postgres_database.sessions,
            managed,
            actor="shop-order",
            sku_id=good.id,
            quantity=1,
            request_id=uuid4(),
            location="",
            action=order_action,
            reservation_id="order-" + str(good.id),
            expected_version=version,
            notes="模拟店铺订单",
        )
        assert view()["good"]["available"] == 1
    r = admin.get(f"{BASE}/skus/{good.id}/history")
    assert r.status_code == 200, r.text
    assert [x["action"] for x in r.json()["items"]] == ["ship", "reserve", "regrade", "receive"]
    assert reconcile(postgres_database.sessions, managed) == {
        "checked": 2,
        "queued": 0,
        "unknown": 0,
    }
