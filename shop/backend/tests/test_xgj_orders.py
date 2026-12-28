"""闲管家自研订单推送、补查、过账幂等及重启恢复。只用本机隔离库和合成报文。"""

import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.cycle_sell_models import CycleSellListing
from app.models import PN, SKU, AuditLog, now_utc
from app.services import warehouse
from app.warehouse_models import WarehouseBinding, WarehouseSku
from app.xgj import order_worker as worker
from app.xgj.open_api import OpenApiError, md5
from app.xgj.order_inbox import Notice, enqueue, has_shortage, shortage_ids
from app.xgj.order_models import OrderCursor, StockOrder

PUSH = "/api/integrations/xgj/orders"
ADMIN = "/api/xgj/orders"
ORDER = "3356220077312640"
SHOP = "shop-one"
NOW = int(time.time()) - 120


def _notice(order=ORDER, ts=NOW, status=12, refund=0):
    return Notice(order_no=order, modify_time=ts, order_status=status, refund_status=refund)


def _sign(raw, delta=0):
    t = int(time.time()) + delta
    return {"appid": "key", "timestamp": str(t), "sign": md5(f"key,{md5(raw)},{t},secret".encode())}


@pytest.fixture
def config(postgres_settings):
    postgres_settings.xgj_order_sync_enabled = True
    postgres_settings.inventree_enabled = True
    postgres_settings.inventree_token = SecretStr("s" * 32)
    postgres_settings.xgj_open_api_read_enabled = True
    postgres_settings.xgj_open_api_app_key = SecretStr("key")
    postgres_settings.xgj_open_api_app_secret = SecretStr("secret")
    postgres_settings.xgj_open_api_shop = SHOP
    postgres_settings.xgj_order_sync_since = NOW - 600
    return postgres_settings


@pytest.fixture
def order(config, postgres_database, users, monkeypatch):
    sessions = postgres_database.sessions
    sku_id = uuid4()
    with sessions.begin() as session:
        pn = PN(
            pn_norm="ORDER",
            pn_display="ORDER",
            created_by=users["admin"].id,
            skus=[SKU(id=sku_id, grade="good")],
        )
        session.add(pn)
        session.flush()
        session.add(
            CycleSellListing(
                pn_id=pn.id,
                sku_id=sku_id,
                condition_bucket="good",
                external_listing_id="222",
                publish_status="published",
                publish_detail={
                    "shop": SHOP,
                    "route": "xgj_open_api",
                    "result": {"item_id": "333"},
                    "request": {"outer_id": str(sku_id)},
                },
            )
        )
    raw = dict(
        order_no=ORDER,
        seller_name=SHOP,
        order_status=12,
        refund_status=0,
        order_type=1,
        order_time=NOW - 1,
        update_time=NOW,
        consign_time=0,
        goods=dict(quantity=2, outer_id=str(sku_id), product_id=222, item_id=333),
        receiver_name="禁止落库",
        receiver_mobile="SECRET_PHONE",
    )
    api = Mock()
    api.post.return_value = raw
    read = Mock(return_value={sku_id: SimpleNamespace(version=7)})
    run = Mock()
    monkeypatch.setattr(worker, "read_balances", read)
    monkeypatch.setattr(worker, "execute_command", run)

    def send(n=None):
        with sessions.begin() as session:
            enqueue(
                session,
                SHOP,
                n
                or _notice(
                    ts=raw["update_time"], status=raw["order_status"], refund=raw["refund_status"]
                ),
            )

    def row():
        with sessions() as session:
            return session.get(StockOrder, (SHOP, ORDER))

    def tick():
        return worker.process_one(sessions, api, config)

    def drain():
        for _ in range(6):
            if not tick():
                return
        pytest.fail("订单未收敛")

    def retry():
        with sessions.begin() as session:
            session.get(StockOrder, (SHOP, ORDER)).wake_at = now_utc()

    return SimpleNamespace(**locals())


@pytest.mark.postgres
def test_disabled_fail_closed(client, postgres_settings):
    assert client.post(PUSH, content=b"broken").status_code == 404
    assert not worker.process_one(None, None, postgres_settings)
    assert not worker.backfill(None, None, postgres_settings)


@pytest.mark.postgres
def test_notification_validates_raw_bytes_deadline_and_admin_controls(order, login_client, client):
    raw = json.dumps(_notice().model_dump(), indent=2).encode()
    for payload, query, expected in [
        (raw + b" ", _sign(raw), 401),
        (raw, _sign(raw, delta=-350), 401),
        (raw, _sign(raw, delta=350), 401),
        (raw, {**_sign(raw), "appid": "other"}, 401),
        (raw, {**_sign(raw), "sign": "x" * 32}, 401),
        (b"{}", _sign(b"{}"), 422),
        (b"x" * 16385, _sign(raw), 413),
    ]:
        assert client.post(PUSH, params=query, content=payload).status_code == expected
    assert not order.row()
    for _ in range(2):
        assert client.post(PUSH, params=_sign(raw), content=raw).json()["result"] == "success"
    assert order.row().sync_status == "pending"
    assert not order.api.post.called
    order.raw["goods"]["item_id"] = 444
    order.drain()
    assert order.row().sync_status == "review"
    assert not order.run.called
    assert login_client("staff").get(ADMIN).status_code == 403
    assert client.get(ADMIN).status_code == 401
    client = login_client()
    r = client.get(ADMIN + "?review_only=true")
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["order_no"] == ORDER
    assert "SECRET_PHONE" not in r.text and "禁止落库" not in r.text
    path = f"{ADMIN}/{ORDER}/retry"
    assert login_client("staff").post(path).status_code == 403
    assert client.post(path).status_code == 202
    assert client.post(path).status_code == 409
    with order.sessions() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "xgj_order_retry")
            )
            == 1
        )
    order.raw["goods"]["item_id"] = 333
    order.drain()
    assert order.row().stock_status == "reserved"
    assert client.get(ADMIN + "?review_only=true").json()["total"] == 0


@pytest.mark.postgres
def test_duplicate_out_of_order_ship_and_refund(order):
    order.send()
    order.drain()
    assert order.row().stock_status == "reserved"
    order.send(_notice(ts=NOW - 1, status=24))
    order.send()
    assert not order.tick()
    order.raw.update(order_status=21, update_time=NOW + 1, consign_time=NOW + 1)
    order.send()
    order.drain()
    assert order.row().stock_status == "shipped"
    order.raw.update(order_status=23, refund_status=5, update_time=NOW + 2)
    order.send()
    order.drain()
    row = order.row()
    assert row.stock_status == "shipped" and row.sync_status == "review"
    assert row.reservation_receipt != row.settlement_receipt
    assert [c.kwargs["action"] for c in order.run.call_args_list] == ["reserve", "ship"]
    assert {c.kwargs["reservation_id"] for c in order.run.call_args_list} == {
        worker.reservation_id(row)
    }
    assert all(c.kwargs["quantity"] == 2 for c in order.run.call_args_list)


@pytest.mark.postgres
def test_pending_refund_then_cancel_does_not_reopen(order):
    order.send()
    order.drain()
    order.raw.update(refund_status=8, update_time=NOW + 1)
    order.send()
    order.drain()
    assert order.row().stock_status == "reserved"
    order.raw.update(order_status=23, refund_status=5, update_time=NOW + 1)
    order.send()
    order.drain()
    assert order.row().stock_status == "cancelled"
    order.raw.update(order_status=12, refund_status=0, update_time=NOW + 2)
    order.send()
    order.drain()
    assert order.row().sync_status == "review"
    assert [c.kwargs["action"] for c in order.run.call_args_list] == ["reserve", "release"]


@pytest.mark.postgres
def test_crash_replays_exact_command_and_finishes_cancellation(order):
    order.send()
    order.run.side_effect = RuntimeError("模拟仓库已提交后进程退出")
    with pytest.raises(RuntimeError):
        order.tick()
    assert order.row().pending_action == "reserve"
    order.raw.update(order_status=24, update_time=NOW + 2)
    order.send()
    assert not order.tick()
    order.retry()
    order.read.return_value[order.sku_id].version = 88
    order.run.side_effect = None
    order.drain()
    first, retry, release = order.run.call_args_list
    assert first.kwargs == retry.kwargs
    assert retry.kwargs["expected_version"] == 7
    assert release.kwargs["expected_version"] == 88
    assert release.kwargs["action"] == "release"
    assert order.row().stock_status == "cancelled"


@pytest.mark.postgres
def test_stale_detail_and_callback_during_fetch(order):
    order.send(_notice(ts=NOW + 1, status=21))
    order.drain()
    assert order.row().attempts == 1
    assert not order.run.called
    order.retry()
    order.raw.update(order_status=21, update_time=NOW + 1)

    def newer(*args):
        order.send(_notice(ts=NOW + 2, status=24))
        return order.raw

    order.api.post.side_effect = newer
    assert order.tick() and not order.run.called
    order.api.post.side_effect = None
    order.raw.update(order_status=24, update_time=NOW + 2)
    order.drain()
    assert not order.run.called
    assert order.row().stock_status == "cancelled"


@pytest.mark.postgres
def test_other_shop_cutover_mismatch_and_late_ship(order):
    order.raw.update(seller_name="other")
    order.send()
    order.drain()
    assert order.row().sync_status == "ignored"
    order.raw.update(seller_name=SHOP, order_time=NOW - 1000, update_time=NOW + 1)
    order.send()
    order.drain()
    assert order.row().sync_status == "ignored" and not order.run.called
    order.raw.update(order_time=NOW - 1, order_status=22, update_time=NOW + 2)
    order.send()
    order.drain()
    assert order.row().stock_status == "shipped"
    order.raw["goods"].update(quantity=4, price=8800)
    order.raw.update(update_time=NOW + 3, pay_amount=35200)
    order.send()
    order.drain()
    assert order.row().sync_status == "review"
    assert order.row().unit_price_cents is None and order.row().paid_cents is None
    assert order.run.call_count == 2


@pytest.mark.postgres
def test_backfill_replays_overlap_and_stops_on_errors(order, monkeypatch):
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: NOW + 120))

    def cursor(session):
        return session.get(OrderCursor, SHOP).through

    packet = dict(count=1, list=[order.raw])
    order.api.post.return_value = packet
    worker.backfill(order.sessions, order.api, order.config)
    with order.sessions.begin() as session:
        through = cursor(session)
        assert NOW < through <= int(time.time())
        session.get(OrderCursor, SHOP).through -= 5
    assert order.row().sync_status == "pending"
    order.api.post.return_value = {"count": 2, "list": [order.raw]}
    with pytest.raises(OpenApiError):
        worker.backfill(order.sessions, order.api, order.config)
    with order.sessions() as session:
        assert cursor(session) == through - 5
    order.api.post.return_value = packet
    worker.backfill(order.sessions, order.api, order.config)
    assert order.api.post.call_args.args[1]["update_time"][0] == through - 305
    order.api.post.return_value = order.raw
    order.drain()
    assert order.run.call_count == 1


def test_page_limit_splits_and_never_advances_on_truncated_second():
    api = Mock()
    api.post.side_effect = [dict(count=10000, list=[]), dict(count=0, list=[])]
    assert worker._window(api, 10, 20) == (15, {})
    api.post.side_effect = [dict(count=10000, list=[])]
    with pytest.raises(OpenApiError):
        worker._window(api, 10, 10)


@pytest.mark.postgres
@pytest.mark.parametrize("cancel", [False, True])
def test_shortage_holds_sale_during_recheck_until_restock_or_cancel(order, login_client, cancel):
    order.run.side_effect = [
        worker.WarehouseError(409, "stale_version", "版本已变"),
        worker.WarehouseError(409, "insufficient_stock", "不足"),
    ]
    order.send()
    assert order.tick()
    assert order.row().pending_action is None
    order.read.return_value[order.sku_id].version = 10
    order.retry()
    order.drain()
    row = order.row()
    assert row.sync_status == "review" and row.stock_status == "none"
    assert row.pending_action is None and row.shortage
    assert order.run.call_args.kwargs["expected_version"] == 10
    with order.sessions() as session:
        assert shortage_ids(session, [uuid4(), order.sku_id]) == {order.sku_id}
    if cancel:
        order.raw.update(order_status=24, update_time=NOW + 1)
        order.send()
    else:
        assert login_client().post(f"{ADMIN}/{ORDER}/retry").status_code == 202
    with order.sessions() as session:
        assert has_shortage(session, order.sku_id)
    order.run.side_effect = None
    order.drain()
    assert order.row().stock_status == ("cancelled" if cancel else "reserved")
    with order.sessions() as session:
        assert not has_shortage(session, order.sku_id)


@pytest.mark.postgres
def test_same_second_notification_prevents_stale_cancellation(order):
    order.send()
    order.drain()
    order.raw.update(order_status=24, update_time=NOW + 1)
    order.send(_notice(ts=NOW + 1, status=21))
    order.drain()
    assert order.row().attempts == 1
    assert order.row().stock_status == "reserved"
    order.raw.update(order_status=21, consign_time=NOW + 1)
    order.retry()
    order.drain()
    assert [c.kwargs["action"] for c in order.run.call_args_list] == ["reserve", "ship"]


@pytest.mark.postgres
def test_single_confirmed_ship_updates_projection_and_replays_lost_ack(order, monkeypatch):
    """保留真实闲管家签名、仓库请求与数据库写入，仅替换出站 HTTP。"""
    order.config.inventree_backend = "external"
    order.postgres_database.configure_inventory(order.config)
    with order.sessions.begin() as session:
        session.add(
            WarehouseBinding(
                pn_id=order.pn.id,
                request_id=uuid4(),
                tracked=False,
                completed=True,
                created_at=now_utc(),
                created_by=order.users["admin"].id,
                payload_hash="0" * 64,
            )
        )
        session.flush()
        session.add(
            WarehouseSku(
                sku_id=order.sku_id,
                tracked=False,
                version=1,
                on_hand=2,
                reserved=0,
                available=2,
                updated_at=now_utc(),
            )
        )
    order.raw.update(order_status=21, consign_time=NOW)
    order.send()
    with order.sessions.begin() as db:
        db.get(StockOrder, (SHOP, ORDER)).legacy_receipt_key = True
    calls = []
    delivered = {}

    def channel(request):
        assert request.url.path == "/api/open/order/detail"
        assert json.loads(request.content) == {"order_no": ORDER}
        query = request.url.params
        stamp = query["timestamp"]
        assert query["sign"] == md5(f"key,{md5(request.content)},{stamp},secret".encode())
        return httpx.Response(200, json={"code": 0, "data": order.raw})

    def inventory(request):
        assert request.headers["authorization"] == "Bearer " + "s" * 32
        payload = json.loads(request.content)
        code = 200
        extra = {}
        if request.url.path == "/v1/command":
            calls.append(payload)
            assert payload["quantity"] == 2
            assert payload["reservation_id"] == f"xgj:{ORDER}"
            assert payload["serials"] == [] and payload["location"] == ""
            command = payload["request_id"]
            replay = command in delivered
            if replay:
                assert payload == delivered[command]
            else:
                assert payload["expected_version"] == len(delivered) + 1
                delivered[command] = payload
                if payload["action"] == "ship":
                    raise httpx.ReadTimeout("模拟已扣库存但回执超时")
                code = 201
            extra = dict(request_id=command, replayed=replay)
        else:
            assert request.url.path == "/v1/balances"
            assert payload == {"sku_ids": [str(order.sku_id)]}
        qty = 0 if len(delivered) == 2 else 2
        reserved = 2 if len(delivered) == 1 else 0
        balance = dict(
            sku_id=str(order.sku_id),
            version=1 + len(delivered),
            tracked=False,
            on_hand=qty,
            reserved=reserved,
            available=qty - reserved,
            locations=[dict(location="01", quantity=qty, reserved=reserved, serials=[])]
            if qty
            else [],
        )
        return httpx.Response(code, json=dict(balances=[balance], **extra))

    client = httpx.Client
    with client(transport=httpx.MockTransport(channel)) as api_client:
        monkeypatch.setattr(worker, "execute_command", warehouse.execute_command)
        monkeypatch.setattr(worker, "read_balances", warehouse.read_balances)
        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kwargs: client(transport=httpx.MockTransport(inventory), **kwargs),
        )
        api = worker.OpenApi(api_client, order.config)
        process = worker.process_one
        assert process(order.sessions, api, order.config)
        assert process(order.sessions, api, order.config)
        assert order.row().pending_action == "ship"
        with order.sessions() as session:
            assert session.get(SKU, order.sku_id).qty_on_hand == 2
            assert session.get(WarehouseSku, order.sku_id).reserved == 2
        order.retry()
        assert process(order.sessions, api, order.config)
        assert process(order.sessions, api, order.config)
        assert not process(order.sessions, api, order.config)
    assert [c["action"] for c in calls] == ["reserve", "ship", "ship"]
    assert len(delivered) == 2
    assert order.row().sync_status == "done"
    with order.sessions() as session:
        assert session.get(SKU, order.sku_id).qty_on_hand == 0
        assert session.get(WarehouseSku, order.sku_id).reserved == 0


def test_callback_excluded_from_access_logs():
    logger = logging.getLogger("uvicorn.access")

    def allowed(path):
        record = logger.makeRecord(
            logger.name,
            logging.INFO,
            "",
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("test", "POST", path, "1.1", 401),
            None,
        )
        return logger.filter(record)

    assert not allowed(PUSH + "?appid=key&timestamp=123&sign=secret")
    assert not allowed(PUSH + "/?appid=key&sign=secret")
    assert allowed("/api/health")

    root = Path(__file__).resolve().parents[2]
    for name in (
        "frontend/nginx.conf",
        "deploy/nginx.production.conf",
        "deploy/acceptance-sandbox/nginx.conf",
    ):
        config = (root / name).read_text()
        location = config.split("location ^~ " + PUSH + " {", 1)[1].split("}", 1)[0]
        assert "access_log off;" in location
        assert "error_log /dev/null;" in location


@pytest.mark.postgres
def test_store_pricing_is_not_shipping_or_total(order, login_client):
    order.raw.update(
        order_status=22,
        pay_amount=16700,
        total_amount=17000,
        express_fee=700,
        refund_amount=0,
        pay_time=NOW,
    )
    order.raw["goods"]["price"] = 8000
    order.send()
    order.drain()
    row = order.row()
    assert row.unit_price_cents == 8000
    assert row.paid_cents == 16700
    from app.xgj.recommend import sold_prices

    with order.sessions() as session:
        assert sold_prices(session, [order.sku_id])[order.sku_id] == 8000
    admin = login_client("admin")
    data = admin.get("/api/xgj/orders?sold_only=true").json()
    assert data["total"] == 1 and data["items"][0]["pn"] == "ORDER"
    assert data["items"][0]["unit_price_cents"] == 8000
    order.raw.update(order_status=23, refund_status=5, refund_amount=16700, update_time=NOW + 1)
    order.send()
    order.drain()
    with order.sessions() as session:
        assert not sold_prices(session, [order.sku_id])
    assert admin.get("/api/xgj/orders?sold_only=true").json()["total"] == 0


@pytest.mark.postgres
def test_authorized_shops_route_and_sync(order, login_client, monkeypatch):
    root = "/api/cycle-sell/shops"
    admin = login_client()
    records = [
        dict(
            authorize_id=9007199254740993 + i,
            user_name=name,
            shop_name="店铺" + str(i),
            user_identity=f"private-{i}",
            authorize_expires=NOW + 10000,
            valid_end_time=NOW + 12000,
            is_valid=i != 2,
        )
        for i, name in enumerate((SHOP, "second", "expired"))
    ]

    def fake(_, endpoint, payload):
        assert endpoint == "user/authorize/list" and payload == {}
        return dict(list=records)

    monkeypatch.setattr(worker.OpenApi, "post", fake)
    assert login_client("staff").post(root + "/sync").status_code == 403
    result = admin.post(root + "/sync")
    assert result.status_code == 200 and "private" not in result.text
    default, other, expired = result.json()["items"]
    assert default["enabled"] and other["valid"] and not other["enabled"]
    assert other["authorize_id"] == "9007199254740994"
    assert admin.post(root + "/" + expired["authorize_id"] + "/enable").status_code == 409
    assert admin.post(root + "/" + other["authorize_id"] + "/enable").status_code == 200
    records[1]["user_identity"] = "changed"
    assert admin.post(root + "/sync").status_code == 409
    records[1]["user_identity"] = "private-1"
    records.pop()
    assert admin.post(root + "/sync").json()["items"][1]["enabled"]
    with order.sessions.begin() as session:
        listing = session.scalar(select(CycleSellListing))
        listing.publish_detail = {**listing.publish_detail, "shop": "second"}
    order.raw.update(seller_name="second", pay_amount=6000)
    order.send()
    order.drain()
    order.run.assert_called_once()
    result = admin.get(ADMIN + "?sold_only=true").json()
    assert result["total"] == 1 and result["items"][0]["shop"] == "second"
    assert (
        result["items"][0]["paid_cents"] == 6000
        and result["items"][0]["stock_status"] == "reserved"
    )
    order.raw.update(update_time=NOW + 1, order_status=21)
    order.send()
    order.drain()
    assert order.run.call_count == 2
    assert admin.get(ADMIN).json()["items"][0]["stock_status"] == "shipped"


@pytest.mark.postgres
def test_shop_stock_order_uses_local_reservation_and_ship_once(order, monkeypatch):
    """单库无需原库存服务令牌，平台通知重放不重复占用或出库。"""
    order.config.inventree_token = SecretStr("")
    order.postgres_database.configure_inventory(order.config)
    monkeypatch.setattr(worker, "read_balances", warehouse.read_balances)
    monkeypatch.setattr(worker, "execute_command", warehouse.execute_command)
    with order.sessions.begin() as db:
        db.add(SKU(pn_id=order.pn.id, grade="bad"))
    warehouse.receive(
        order.sessions,
        order.config,
        order.users["admin"].id,
        warehouse.Receipt(
            request_id=uuid4(),
            notes="订单入库",
            lines=[dict(pn="ORDER", grade="good", location="A1", quantity=3)],
        ),
    )
    order.send()
    order.drain()
    assert order.row().stock_status == "reserved"
    with order.sessions() as db:
        balance = db.get(WarehouseSku, order.sku_id)
        assert (balance.on_hand, balance.reserved, balance.available) == (3, 2, 1)
    order.raw.update(order_status=21, consign_time=NOW + 1, update_time=NOW + 1)
    for _ in range(2):
        order.send()
        order.drain()
    assert order.row().stock_status == "shipped"
    with order.sessions() as db:
        balance = db.get(WarehouseSku, order.sku_id)
        assert (balance.on_hand, balance.reserved, balance.available) == (1, 0, 1)
        assert db.get(SKU, order.sku_id).qty_on_hand == 1
        history = warehouse.history(order.config, order.sku_id, db)
        assert [item.action for item in history.items] == ["ship", "reserve", "receive"]


@pytest.mark.postgres
def test_detail_newer_than_notice_feeds_actual_listing_and_restock_default(order, login_client):
    order.raw.update(
        order_status=22, pay_amount=16000, refund_amount=0, pay_time=NOW, update_time=NOW + 2
    )
    order.raw["goods"]["price"] = 8000
    order.send(_notice(status=11))
    order.drain()
    admin = login_client()
    assert admin.get(ADMIN + "?sold_only=true").json()["total"] == 1
    inventory = "/api/cycle-sell/inventory"
    with order.sessions.begin() as db:
        listing = db.scalar(select(CycleSellListing))
        old = listing.publish_detail
        listing.publish_detail = {**old, "request": {**old["request"], "list_price_cents": 9500}}
    live = admin.get(inventory).json()["items"][0]
    assert live["price"] == 9500 and live["last_sale_price_cents"] == 8000
    with order.sessions.begin() as db:
        db.scalar(select(CycleSellListing)).publish_status = "offline"
    restock = admin.get(inventory).json()["items"][0]
    assert restock["price"] == 8000 and restock["previous_price_cents"] == 9500
    assert restock["price_source"] == "last_sale"
    order.send(_notice(ts=NOW + 3, status=23, refund=5))
    assert "last_sale_price_cents" not in admin.get(inventory).json()["items"][0]


@pytest.mark.postgres
def test_secondary_notice_waits_until_administrator_adds_shop(order):
    from app.xianguanjia_models import XianguanjiaAuthorization

    order.raw["seller_name"] = "another"
    with order.sessions.begin() as db:
        listing = db.scalar(select(CycleSellListing))
        listing.publish_detail = {**listing.publish_detail, "shop": "another"}
    order.send()
    order.drain()
    order.run.assert_not_called()
    with order.sessions.begin() as db:
        db.add(
            XianguanjiaAuthorization(
                authorize_id=104,
                shop_login="another",
                shop_name="二店",
                identity_digest="a" * 64,
                valid_until=int(time.time()) + 3600,
                status="active",
            )
        )
    order.drain()
    order.run.assert_called_once()
    assert order.run.call_args.kwargs["action"] == "reserve"


def test_stock_identifiers_are_unique_for_same_number_in_two_shops():
    from uuid import NAMESPACE_URL, uuid5

    a = StockOrder(shop="a/b", order_no=ORDER)
    b = StockOrder(shop="a%2Fb", order_no=ORDER)
    legacy = StockOrder(shop="a/b", order_no=ORDER, legacy_receipt_key=True)
    assert len({worker.reservation_id(row) for row in (a, b, legacy)}) == 3
    assert worker.reservation_id(legacy) == f"xgj:{ORDER}"
    for action in ("reserve", "ship", "release", "retry"):
        assert len({worker.receipt_id(row, action) for row in (a, b, legacy)}) == 3
        assert worker.receipt_id(legacy, action) == uuid5(
            NAMESPACE_URL, f"https://open.goofish.pro/order/{ORDER}/{action}"
        )


@pytest.mark.postgres
def test_two_shops_same_order_number_do_not_share_a_stock_hold(order):
    order.config.inventree_token = SecretStr("")
    order.postgres_database.configure_inventory(order.config)
    with order.sessions.begin() as db:
        db.add(SKU(pn_id=order.pn.id, grade="bad"))
    warehouse.receive(
        order.sessions,
        order.config,
        order.users["admin"].id,
        warehouse.Receipt(
            request_id=uuid4(),
            notes="双店测试",
            lines=[dict(pn="ORDER", grade="good", location="A", quantity=3)],
        ),
    )

    def post(store, action):
        key = StockOrder(shop=store, order_no=ORDER)
        with order.sessions() as db:
            version = db.get(WarehouseSku, order.sku_id).version
        warehouse.execute_command(
            order.sessions,
            order.config,
            request_id=worker.receipt_id(key, action),
            actor="xgj-order",
            sku_id=order.sku_id,
            action=action,
            location="",
            quantity=1,
            expected_version=version,
            notes="原单",
            reservation_id=worker.reservation_id(key),
        )

    post("A", "reserve")
    post("B", "reserve")
    with order.sessions() as db:
        assert db.get(WarehouseSku, order.sku_id).reserved == 2
    post("B", "release")
    post("A", "ship")
    with order.sessions() as db:
        item = db.get(WarehouseSku, order.sku_id)
        assert (item.reserved, item.available, item.on_hand) == (0, 2, 2)


@pytest.mark.postgres
def test_multi_shop_listings_route_orders_by_shop_and_ids(order):
    from app.xianguanjia_models import XianguanjiaAuthorization

    with order.sessions.begin() as db:
        db.add(
            XianguanjiaAuthorization(
                authorize_id=501,
                shop_login="shop-two",
                shop_name="二店",
                identity_digest="e" * 64,
                valid_until=int(time.time()) + 3600,
                status="active",
            )
        )
        db.add(
            CycleSellListing(
                pn_id=order.pn.id,
                sku_id=order.sku_id,
                shop_login="shop-two",
                condition_bucket="good",
                external_listing_id="555",
                publish_status="published",
                publish_detail={
                    "shop": "shop-two",
                    "route": "xgj_open_api",
                    "result": {"item_id": "666"},
                    "request": {"outer_id": str(order.sku_id)},
                },
            )
        )
    # 订单来自 shop-two 但携带 shop-one 的 product_id/item_id，应进入 review 人工核对
    order.raw.update(
        order_no="9990000000000001",
        seller_name="shop-two",
        goods=dict(quantity=1, outer_id=str(order.sku_id), product_id=222, item_id=333),
    )
    with order.sessions.begin() as session:
        enqueue(session, "shop-two", _notice(order="9990000000000001"))
    order.drain()
    with order.sessions() as session:
        assert session.get(StockOrder, ("shop-two", "9990000000000001")).sync_status == "review"
    order.run.assert_not_called()

    # 订单携带 shop-two 的正确 product_id/item_id，正常预占
    order.raw.update(
        order_no="9990000000000002",
        seller_name="shop-two",
        goods=dict(quantity=1, outer_id=str(order.sku_id), product_id=555, item_id=666),
    )
    with order.sessions.begin() as session:
        enqueue(session, "shop-two", _notice(order="9990000000000002"))
    order.drain()
    with order.sessions() as session:
        assert session.get(StockOrder, ("shop-two", "9990000000000002")).stock_status == "reserved"
    order.run.assert_called_once()
