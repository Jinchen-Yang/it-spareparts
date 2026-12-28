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
            pn_norm=ident.upper(),
            created_by=users["admin"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        db.add(pn)
        db.flush()
        return pn


@pytest.fixture
def managed(postgres_settings):
    postgres_settings.inventree_backend = "external"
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


@pytest.mark.parametrize(
    "backend",
    [
        "shop",
        pytest.param(
            "external",
            marks=pytest.mark.skipif(
                not os.getenv("TEST_STOCK_LOOPBACK"), reason="仅连接专用的一次性仓库"
            ),
        ),
    ],
)
@pytest.mark.parametrize("tracked", [True, False])
def test_stock_loopback(
    backend, managed, product, login_client, postgres_database, tracked, monkeypatch
):
    """InvenTree 测试容器中会保留合成 SKU。严禁连接日常开发仓库或生产系统。"""
    managed.inventree_backend = backend
    if backend == "external":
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
    if tracked and backend == "external":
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


def test_local_receipts_are_atomic_and_idempotent(
    product, postgres_settings, login_client, postgres_database
):
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    admin = login_client()
    good = {"pn": product.pn_display.lower(), "grade": "good", "location": "A", "quantity": 3}
    bad = dict(good, grade="bad", quantity=2, location="hold")
    lines = [good, bad]
    batch = {"request_id": str(uuid4()), "notes": "采购入库", "lines": lines}
    assert login_client("staff").post(BASE + "/receipts", json=batch).status_code == 403
    for replayed in (False, True):
        r = admin.post(BASE + "/receipts", json=batch)
        assert r.status_code == 200, r.text
        assert r.json() == dict(
            request_id=batch["request_id"], lines=2, quantity=5, replayed=replayed
        )
    assert admin.post(BASE + "/receipts", json=dict(batch, notes="换单")).status_code == 409
    rows = admin.get(BASE + "/skus").json()["items"][0]["skus"]
    assert {r["grade"]: r["balance"]["available"] for r in rows} == {"good": 3, "bad": 0}
    assert {r["grade"]: r["qty_on_hand"] for r in rows} == {"good": 3, "bad": 2}
    invalid = dict(batch, request_id=str(uuid4()), lines=[good, dict(bad, serials=["s1", "s2"])])
    assert admin.post(BASE + "/receipts", json=invalid).status_code == 422
    assert admin.get(BASE + "/skus").json()["items"][0]["skus"] == rows


@pytest.fixture()
def local(postgres_database, postgres_settings):
    postgres_settings.inventree_enabled = True
    postgres_settings.inventree_token = SecretStr("")
    postgres_database.configure_inventory(postgres_settings)
    return postgres_settings


def _batch(product, **overrides):
    line = dict(pn=product.pn_display, grade="good", location="A1", quantity=1)
    return stock.Receipt(request_id=uuid4(), notes="实收", lines=[line | overrides])


def test_shop_receipt_serial_returns_and_immutable_history(
    local, product, postgres_database, users
):
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError

    from app.stock_cutover import report
    from app.warehouse_models import WarehouseMovement, WarehouseReceipt

    sessions = postgres_database.sessions
    user_id = users["admin"].id
    key = product.skus[0].id

    def receive(**opts):
        return stock.receive(sessions, local, user_id, _batch(product, serials=["SN-01"], **opts))

    batch = receive()
    with pytest.raises(stock.WarehouseError, match="序列号已入库"):
        receive(grade="bad")
    with pytest.raises(stock.WarehouseError, match="不重复"):
        stock.receive(sessions, local, user_id, _batch(product))
    stock.execute_command(
        sessions,
        local,
        request_id=uuid4(),
        sku_id=key,
        actor="admin",
        action="issue",
        quantity=1,
        location="A1",
        expected_version=1,
        notes="出库",
        serials=["SN-01"],
    )
    with pytest.raises(stock.WarehouseError, match="原档"):
        receive()
    with pytest.raises(stock.WarehouseError, match="原档"):
        receive(grade="bad", location="HOLD")
    receive(location="hold")
    balance = stock.read_balances(sessions, [key])[key]
    assert (balance.version, balance.on_hand, balance.available) == (3, 1, 0)
    assert balance.locations[0].serials == ["SN-01"]
    for model in (WarehouseReceipt, WarehouseMovement):
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.execute(update(model).values(request_id=batch["request_id"]))
    assert not report(sessions, backend="shop")["blocked"]
    assert report(sessions, backend="external")["blockers"]["wrong_backend"]["count"] == 1


def test_shop_concurrent_last_piece_and_retry(local, product, postgres_database, users):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError

    from app.stock_cutover import report
    from app.warehouse_models import WarehouseReservation

    sessions = postgres_database.sessions
    sku_id = product.skus[0].id
    batch = _batch(product)

    def two_requests(call):
        barrier = Barrier(2, timeout=10)

        def task(i):
            barrier.wait()
            return call(i)

        with ThreadPoolExecutor(max_workers=2) as workers:
            return list(workers.map(task, range(2)))

    results = two_requests(lambda _: stock.receive(sessions, local, users["admin"].id, batch))
    assert sorted(r["replayed"] for r in results) == [False, True]

    def command(action, version, **opts):
        payload = dict(
            actor="tester",
            sku_id=sku_id,
            quantity=1,
            location="",
            notes="确认库存",
            request_id=uuid4(),
            action=action,
            expected_version=version,
        )
        return stock.execute_command(sessions, local, **(payload | opts))

    def reserve(i):
        try:
            command("reserve", 1, reservation_id=str(i))
        except stock.WarehouseError as exc:
            return exc.code
        return "ok"

    winners = two_requests(reserve)
    assert sorted(winners) == ["ok", "stale_version"]
    winner = str(winners.index("ok"))
    assert not report(sessions, backend="shop")["blocked"]
    with pytest.raises(stock.WarehouseError, match="占用"):
        command("count", 2, location="A1", quantity=0)
    with pytest.raises(stock.WarehouseError, match="占用"):
        command("transfer", 2, location="A1", destination="A2")
    with pytest.raises(stock.WarehouseError, match="占用"):
        command("ship", 2, reservation_id="wrong")
    release_id = uuid4()
    results = two_requests(
        lambda _: command("release", 2, reservation_id=winner, request_id=release_id)
    )
    assert sorted(r.replayed for r in results) == [False, True]
    with sessions() as db:
        assert db.get(WarehouseReservation, winner).state == "released"
        assert db.get(WarehouseSku, sku_id).available == 1
    with pytest.raises(IntegrityError), sessions.begin() as db:
        db.execute(update(WarehouseReservation).values(state="reserved"))
    assert command("count", 3, location="A1", quantity=0).balances[0].on_hand == 0
    with sessions() as db:
        assert db.get(SKU, sku_id).qty_on_hand == 0


def test_shop_locked_pn_does_not_consume_request(local, product, postgres_database, users):
    sessions = postgres_database.sessions
    batch = _batch(product)

    def request():
        return stock.receive(sessions, local, users["admin"].id, batch)

    with sessions.begin() as db:
        db.get(PN, product.id, with_for_update=True)
        with pytest.raises(stock.WarehouseError) as err:
            request()
        assert err.value.code == "busy" and err.value.status_code == 503
    assert not request()["replayed"]
    assert request()["replayed"]


def test_reconcile_routes_each_grade_to_current_shop(product, postgres_database):
    import time
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.cycle_sell_models import CycleSellListing
    from app.warehouse_worker import restrict_sales
    from app.xianguanjia_models import XgjPublishJob, XianguanjiaAuthorization

    sessions = postgres_database.sessions
    with sessions.begin() as db:
        for idx, sku in enumerate(product.skus):
            db.add(
                XianguanjiaAuthorization(
                    authorize_id=800 + idx,
                    shop_login="店铺" + sku.grade,
                    shop_name="店铺" + sku.grade,
                    identity_digest=f"{idx + 1}" * 64,
                    valid_until=int(time.time()) + 3600,
                    status="active",
                )
            )
            db.add(
                CycleSellListing(
                    pn_id=product.id,
                    sku_id=sku.id,
                    condition_bucket=sku.grade,
                    publish_status="published",
                    external_listing_id=str(sku.id),
                    publish_detail={
                        "route": "xgj_open_api",
                        "shop": "店铺" + sku.grade,
                        "request": {"qty": 3, "list_price_cents": 100},
                    },
                )
            )
    disabled_config = SimpleNamespace(
        xgj_open_api_ready=True,
        xgj_open_api_shop="默认店",
        xgj_open_api_shop_name="默认店",
        xgj_auto_stock_cap_enabled=False,
    )
    rows = {sku.id: SimpleNamespace(available=int(sku.grade == "good")) for sku in product.skus}
    assert restrict_sales(sessions, disabled_config, rows) == 0
    config = SimpleNamespace(
        xgj_open_api_ready=True,
        xgj_open_api_shop="默认店",
        xgj_open_api_shop_name="默认店",
        xgj_auto_stock_cap_enabled=True,
    )
    assert restrict_sales(sessions, config, rows) == 2
    assert restrict_sales(sessions, config, rows) == 0
    with sessions() as db:
        jobs = db.scalars(select(XgjPublishJob)).all()
        assert {j.request["shop"]: j.request["warehouse_limit"] for j in jobs} == {
            "店铺good": 1,
            "店铺bad": 0,
        }


def test_restrict_sales_fans_out_to_all_shops_when_enabled(product, postgres_database):
    import time
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.cycle_sell_models import CycleSellListing
    from app.warehouse_worker import restrict_sales
    from app.xianguanjia_models import XgjPublishJob, XianguanjiaAuthorization

    sessions = postgres_database.sessions
    sku = product.skus[0]
    with sessions.begin() as db:
        db.add(
            XianguanjiaAuthorization(
                authorize_id=810,
                shop_login="shop-b",
                shop_name="二店",
                identity_digest="b" * 64,
                valid_until=int(time.time()) + 3600,
                status="active",
            )
        )
        db.add(
            XianguanjiaAuthorization(
                authorize_id=811,
                shop_login="shop-disabled",
                shop_name="停用店",
                identity_digest="c" * 64,
                valid_until=int(time.time()) + 3600,
                status="disabled",
            )
        )
        for shop_name, ext_id in [("shop-a", "101"), ("shop-b", "102"), ("shop-disabled", "103")]:
            db.add(
                CycleSellListing(
                    pn_id=product.id,
                    sku_id=sku.id,
                    shop_login=shop_name,
                    condition_bucket=sku.grade,
                    publish_status="published",
                    external_listing_id=ext_id,
                    publish_detail={
                        "route": "xgj_open_api",
                        "shop": shop_name,
                        "request": {"qty": 3, "list_price_cents": 100},
                    },
                )
            )
    rows = {sku.id: SimpleNamespace(available=1)}
    assert (
        restrict_sales(
            sessions,
            SimpleNamespace(
                xgj_open_api_ready=True,
                xgj_open_api_shop="shop-a",
                xgj_open_api_shop_name="一店",
                xgj_auto_stock_cap_enabled=False,
            ),
            rows,
        )
        == 0
    )
    config = SimpleNamespace(
        xgj_open_api_ready=True,
        xgj_open_api_shop="shop-a",
        xgj_open_api_shop_name="一店",
        xgj_auto_stock_cap_enabled=True,
    )
    assert restrict_sales(sessions, config, rows) == 2
    with sessions() as db:
        jobs = db.scalars(select(XgjPublishJob)).all()
        assert {j.request["shop"]: j.request["warehouse_limit"] for j in jobs} == {
            "shop-a": 1,
            "shop-b": 1,
        }


def test_shop_closed_on_mixed_backends(local, product, postgres_database, users, monkeypatch):
    from app.xgj.listing_offer import balances_for_publication

    sessions = postgres_database.sessions
    stock.receive(sessions, local, users["admin"].id, _batch(product))
    key = product.skus[0].id
    external = local.model_copy(
        update={"inventree_backend": "external", "inventree_token": SecretStr("x" * 48)}
    )
    monkeypatch.setattr(stock, "_post", lambda *args: pytest.fail("不得向原仓请求已接管的单库商品"))
    with sessions() as db:
        assert balances_for_publication(db, local, [key])[key].available == 1
        assert balances_for_publication(db, external, [key]) == {}
        with pytest.raises(stock.WarehouseError):
            stock.history(external, key, db)
    assert reconcile(sessions, external) == dict(checked=0, queued=0, unknown=2)
    with pytest.raises(stock.WarehouseError):
        stock.execute_command(
            sessions,
            external,
            request_id=uuid4(),
            actor="admin",
            sku_id=key,
            quantity=1,
            location="A1",
            action="issue",
            expected_version=1,
            notes="测试",
        )
    assert stock.read_balances(sessions, [key])[key].on_hand == 1


def test_receipt_rejects_unsupported_input_before_writing():
    from pydantic import ValidationError

    line = dict(pn=" A1 ", grade="good", location=" 01 ", quantity=1)
    payload = dict(request_id=uuid4(), notes="开箱", lines=[line])
    parsed = stock.Receipt.model_validate(payload)
    assert parsed.lines[0].pn == "A1" and parsed.lines[0].location == "01"
    assert parsed.lines[0].serials == []
    for override in (
        {"pn": "A\x001"},
        {"grade": "other"},
        {"location": "  "},
        {"quantity": True},
        {"quantity": "3"},
        {"quantity": 1.5},
        {"quantity": 0},
        {"quantity": 399961},
        {"serials": [""]},
        {"serials": ["s"] * 501},
        {"qty": 5},
    ):
        with pytest.raises(ValidationError):
            stock.Receipt.model_validate(dict(payload, lines=[line | override]))
    for override in (
        {"notes": "\x00"},
        {"lines": []},
        {"lines": [line] * 101},
        {"lines": [dict(line, serials=["s"] * 500)] * 5},
    ):
        with pytest.raises(ValidationError):
            stock.Receipt.model_validate(payload | override)
