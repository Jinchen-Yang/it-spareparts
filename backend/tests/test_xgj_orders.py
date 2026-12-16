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
    assert {c.kwargs["reservation_id"] for c in order.run.call_args_list} == {f"xgj:{ORDER}"}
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
    order.raw["goods"]["quantity"] = 4
    order.raw.update(update_time=NOW + 3)
    order.send()
    order.drain()
    assert order.row().sync_status == "review"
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
