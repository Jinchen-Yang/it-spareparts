"""D-0085 商城实收。只在每例自己的 schema 模拟交接契约，走真实库房、鉴权与事务。"""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text

from app.auth import csrf_for_token, hash_token
from app.catalog_import_models import CatalogPartLink
from app.main import create_app
from app.models import PN, SKU, now_utc
from app.services import return_handoffs
from app.warehouse_models import WarehouseMovement, WarehousePosition, WarehouseSku

pytestmark = pytest.mark.postgres
BASE = "/api/return-handoffs"
HANDOFF = UUID("e4af0a6e-2599-4183-bd67-e59bbfdd87b3")
DETAIL = f"{BASE}/{HANDOFF}"

# 只模拟接收端可见的最小 SQL 契约，主站另测来源授权、并发与历史重放。
CONTRACT = """
CREATE TABLE shop_return_handoffs (
    handoff_id uuid PRIMARY KEY, part_id bigint, pn text, condition text,
    qty bigint, received_qty bigint, remaining_qty bigint, status text,
    version integer, created_at timestamptz, updated_at timestamptz,
    private_field text DEFAULT '不应返回'
);
CREATE TABLE demo_events (
    event_id uuid DEFAULT gen_random_uuid(), replayed boolean DEFAULT false,
    key text PRIMARY KEY, snapshot shop_return_handoffs
);
CREATE VIEW demo_result AS SELECT event_id, replayed, (snapshot).* FROM demo_events;
CREATE FUNCTION receive_return(uuid, integer, bigint, uuid, text) RETURNS SETOF demo_result
LANGUAGE plpgsql AS $$
DECLARE h shop_return_handoffs;
BEGIN
    IF EXISTS (SELECT FROM demo_events WHERE key = $5) THEN
        RETURN QUERY SELECT event_id, true, (snapshot).* FROM demo_events WHERE key = $5;
        RETURN;
    END IF;
    UPDATE shop_return_handoffs
    SET received_qty = received_qty + $3,
        remaining_qty = CASE WHEN $3 = 0 THEN 0 ELSE remaining_qty - $3 END,
        version = version + 1, status = CASE WHEN $3 = 0 THEN 'rejected'
        WHEN remaining_qty = $3 THEN 'received' ELSE 'partial' END
    WHERE handoff_id = $1 AND version = $2 AND remaining_qty >= $3
        AND status IN ('pending', 'partial') RETURNING * INTO h;
    IF NOT FOUND THEN RAISE EXCEPTION 'private conflict'; END IF;
    INSERT INTO demo_events (key, snapshot) VALUES ($5, h);
    RETURN QUERY SELECT event_id, replayed, (snapshot).* FROM demo_events WHERE key = $5;
END $$;
CREATE FUNCTION reject_return(uuid, integer, uuid, text) RETURNS SETOF demo_result
LANGUAGE sql AS $$ SELECT * FROM receive_return($1, $2, 0, $3, $4) $$;
CREATE TABLE demo_accounts (digest text PRIMARY KEY, actor uuid);
CREATE FUNCTION shop_principal(text) RETURNS uuid LANGUAGE sql AS $$
    SELECT actor FROM demo_accounts WHERE digest = $1
$$;
"""


@pytest.fixture
def inbox(postgres_settings, postgres_database, users):
    postgres_settings.unified_mode = True
    postgres_settings.unified_return_handoffs_enabled = True
    postgres_settings.inventree_enabled = True
    postgres_settings.inventree_backend = "shop"

    @event.listens_for(postgres_database.engine, "before_cursor_execute", retval=True)
    def isolated(conn, cursor, statement, params, context, many):
        return statement.replace("unified.", postgres_database.test_schema + "."), params

    with postgres_database.sessions.begin() as db:
        db.connection().exec_driver_sql(CONTRACT)
        db.execute(
            text("INSERT INTO demo_accounts VALUES (:digest, :actor)"),
            [{"digest": hash_token(key), "actor": user.id} for key, user in users.items()],
        )
        db.execute(
            text(
                "INSERT INTO shop_return_handoffs VALUES "
                "(:id, 42, 'OLD', '坏件', 3, 0, 3, 'pending', 1, now(), now())"
            ),
            {"id": HANDOFF},
        )
        # 同名的另一个商品不可取代稳定 ID 已映射的原商品。
        for name in ("OLD", "CURRENT"):
            pn = PN(
                pn_display=name,
                pn_norm=name,
                created_by=users["admin"].id,
                skus=[SKU(grade="good"), SKU(grade="bad")],
            )
            db.add(pn)
        db.flush()
        db.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=42,
                pn_id=pn.id,
                pn_std=pn.pn_display,
                status="active",
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
    return pn


@pytest.fixture
def client(inbox, postgres_settings, postgres_database):
    app = create_app(postgres_settings, database=postgres_database)
    with TestClient(app) as client:
        yield client


def identify(client, user="admin"):
    client.cookies.set("itsp_shop_sid", user)
    client.headers["X-CSRF-Token"] = csrf_for_token(user)


def bind(client, pn, tracked):
    result = client.post(
        "/api/warehouse/bind",
        json=dict(pn_id=str(pn.id), request_id=str(uuid4()), tracked=tracked),
    )
    assert result.status_code == 200, result.text


def receipt(**changes):
    return dict(
        request_id=str(uuid4()), version=1, quantity=1, grade="bad", serials=["SN-1"]
    ) | changes


def test_standalone_disabled(login_client):
    assert login_client().get(BASE).status_code == 404


def test_permissions_and_strict_input(inbox, client, postgres_settings):
    postgres_settings.unified_return_handoffs_enabled = False
    assert client.get(BASE).status_code == 404
    postgres_settings.unified_return_handoffs_enabled = True
    assert client.get(BASE).status_code == 401
    identify(client, "staff")
    assert client.get(BASE).status_code == 403
    assert client.post(DETAIL + "/receive", json=receipt()).status_code == 403
    identify(client)
    payload = receipt()
    assert client.post(DETAIL + "/receive", json=payload | {"location": "A"}).status_code == 422
    assert client.post(DETAIL + "/receive", json=receipt(quantity=True)).status_code == 422
    postgres_settings.inventree_backend = "external"
    assert client.post(DETAIL + "/receive", json=payload).status_code == 409
    del client.headers["X-CSRF-Token"]
    assert client.post(DETAIL + "/receive", json=payload).status_code == 403
    assert client.post(DETAIL + "/reject", json=payload).status_code == 403


def test_partial_receive_replay_rollback_and_reject(inbox, client, postgres_database):
    identify(client)
    pending = client.get(BASE)
    assert pending.headers["cache-control"] == "no-store"
    assert pending.json()["items"] == [client.get(DETAIL).json()]
    assert pending.json()["items"][0]["tracked"] is None
    assert "private_field" not in pending.text
    payload = receipt()
    url = DETAIL + "/receive"
    assert client.post(url, json=payload).status_code == 409
    bind(client, inbox, True)
    assert client.post(url, json=receipt(serials=[])).status_code == 422
    first = client.post(url, json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "partial" and "private_field" not in first.text
    assert client.get(DETAIL).json()["tracked"] is True
    assert client.post(url, json=payload).json() == first.json() | {"replayed": True}
    assert client.post(url, json=payload | {"grade": "good"}).status_code == 409
    assert client.post(url, json=payload | {"serials": ["other"]}).status_code == 409
    for invalid in (receipt(), receipt(version=2, quantity=3), receipt(version=2, grade="good")):
        conflict = client.post(url, json=invalid)
        assert conflict.status_code == 409 and "private conflict" not in conflict.text
    assert client.get(DETAIL).json()["version"] == 2
    second = receipt(version=2, grade="good", serials=["SN-2"])
    assert client.post(url, json=second).json()["remaining_qty"] == 1
    reject = dict(version=3, request_id=str(uuid4()))
    assert client.post(DETAIL + "/reject", json=reject).json()["status"] == "rejected"
    assert client.post(DETAIL + "/reject", json=reject).json()["replayed"]
    assert client.get(BASE).json()["total"] == 0
    assert client.get(BASE + "?scope=all").json()["total"] == 1
    assert client.post(url, json=payload).json() == first.json() | {"replayed": True}
    with postgres_database.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM demo_events")) == 3
        moves = db.scalars(select(WarehouseMovement).order_by(WarehouseMovement.id)).all()
        assert len(moves) == 2 and str(moves[0].request_id) == first.json()["event_id"]
        assert {m.sku_id for m in moves} == {s.id for s in inbox.skus}
        assert {p.location for p in db.scalars(select(WarehousePosition))} == {"HOLD"}
        for sku in inbox.skus:
            balance = db.get(WarehouseSku, sku.id)
            assert balance.on_hand == 1 and balance.available == 0


def test_unlinked_part_never_falls_back_to_same_pn(inbox, client, postgres_database):
    identify(client)
    bind(client, inbox, False)
    with postgres_database.sessions.begin() as db:
        db.execute(text("UPDATE shop_return_handoffs SET part_id=43"))
    data = receipt(quantity=3, serials=[])
    assert client.post(DETAIL + "/receive", json=data).status_code == 409
    with postgres_database.sessions.begin() as db:
        assert not db.scalar(select(WarehouseMovement))
        assert not db.scalar(text("SELECT count(*) FROM demo_events"))
        db.execute(text("UPDATE shop_return_handoffs SET part_id=42"))
    assert client.post(DETAIL + "/receive", json=data).json()["status"] == "received"
    assert client.get(DETAIL).json()["tracked"] is False


def test_concurrent_receipts_only_one_posts_to_hold(inbox, client, postgres_database, users):
    identify(client)
    bind(client, inbox, False)

    def receive(_):
        data = return_handoffs.Receive(**receipt(quantity=3, serials=[]))
        with postgres_database.sessions() as db:
            try:
                return_handoffs.apply(db, users["admin"].id, HANDOFF, data)
            except HTTPException as error:
                return error.status_code
            return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(receive, range(2))) == [200, 409]
    with postgres_database.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM demo_events")) == 1
        position = db.scalars(select(WarehousePosition)).one()
        assert position.location == "HOLD" and position.quantity == 3


def test_shared_replay_without_local_receipt_never_books_stock(inbox, client, postgres_database):
    identify(client)
    bind(client, inbox, False)
    data = receipt(quantity=3, serials=[])
    with postgres_database.sessions.begin() as db:
        db.execute(
            text(
                "INSERT INTO demo_events(key, snapshot) SELECT :key, h FROM shop_return_handoffs h"
            ),
            {"key": data["request_id"]},
        )
    assert client.post(DETAIL + "/receive", json=data).status_code == 409
    with postgres_database.sessions() as db:
        assert not db.scalar(select(WarehouseMovement))
        assert not db.scalar(select(WarehousePosition))
