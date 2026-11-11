"""维修入库：直接可买，流水来源是维修，闲管家模块不发网络。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.catalog_import_models import CatalogPartLink
from app.cycle_sell_models import CycleSellDelivery
from app.inventory_models import StockTxn
from app.models import PN, SKU, AliasMerge, PnMergeReservation, now_utc

TOKEN = "cycle-sell-test-token-value-0032b"
pytestmark = pytest.mark.postgres


def _enable(app):
    app.state.settings.cycle_sell_token_sha256 = SecretStr(
        hashlib.sha256(TOKEN.encode()).hexdigest()
    )


def _product(database, users, name="MZ7LH960"):
    with database.sessions.begin() as session:
        pn = PN(pn_norm=name, pn_display=name, created_by=users["admin"].id, catalog_active=True)
        pn.skus = [SKU(grade="good"), SKU(grade="bad")]
        session.add(pn)
        session.flush()
        pn_id = pn.id
    with database.sessions.begin() as session:
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=42,
                pn_id=pn_id,
                pn_std=name,
                status="active",
                merged_into_part_id=None,
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
    return pn_id


def _post(client, delivery="11111111-1111-4111-8111-111111111111"):
    return client.post(
        "/api/integrations/cycle/sell-intents",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={
            "schemaVersion": 1,
            "deliveryId": delivery,
            "unitId": 7,
            "partId": 42,
            "conditionBucket": "good",
            "qty": 1,
        },
    )


def test_empty_credential_is_404(client):
    response = client.post("/api/integrations/cycle/sell-intents", json={"schemaVersion": 1})
    assert response.status_code == 404
    assert response.json()["detail"] == "not_enabled"


def test_stock_in_is_buyable_and_second_post_does_not_add_again(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users)
    saved = client.put(
        "/api/cycle-sell/settings",
        json={"operator_user_id": "not-a-login"},
    )
    assert saved.status_code == 401

    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    assert login.status_code == 200, login.text
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    saved = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert saved.status_code == 200, saved.text

    first = _post(client)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "applied"
    assert first.headers["cache-control"] == "no-store"
    assert test_app.state.listing_publisher.calls[0].part_id == 42
    assert test_app.state.listing_publisher.calls[0].list_price_cents is None

    second = _post(client)
    assert second.json()["status"] == "unchanged"
    with postgres_database.sessions() as session:
        sku = (
            session.query(SKU).join(PN).filter(PN.pn_norm == "MZ7LH960", SKU.grade == "good").one()
        )
        assert sku.qty_on_hand == 1
        txn = session.query(StockTxn).one()
        assert txn.kind == "in"
        assert txn.reason == "维修循环入库"
        assert txn.origin["source"] == "维修"
        assert txn.operator_id == users["admin"].id
        assert txn.qty == 1

    rows = client.get("/api/cycle-sell/deliveries")
    assert rows.status_code == 200
    assert rows.json()["items"][0]["buyable"] is True
    assert rows.json()["items"][0]["pn_display"] == "MZ7LH960"


def test_missing_operator_then_fill_stocks_the_waiting_unit(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users)
    blocked = _post(client, delivery=str(uuid4()))
    assert blocked.json()["status"] == "blocked"
    assert blocked.json()["blockCode"] == "missing_operator"
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    saved = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert saved.status_code == 200
    rows = client.get("/api/cycle-sell/deliveries")
    assert rows.json()["items"][0]["buyable"] is True


def _login(client, users):
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    assert login.status_code == 200, login.text
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    saved = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert saved.status_code == 200, saved.text


def test_merge_reservation_refuses_stock_until_it_is_cleared(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users)
    _login(client, users)
    with postgres_database.sessions.begin() as session:
        source = session.query(PN).filter(PN.pn_norm == "MZ7LH960").one()
        target = PN(
            pn_norm="MERGE-TGT",
            pn_display="MERGE-TGT",
            created_by=users["admin"].id,
            catalog_active=True,
        )
        session.add(target)
        session.flush()
        merge = AliasMerge(
            source_pn_id=source.id,
            target_pn_id=target.id,
            idempotency_key=uuid4(),
            snapshot={},
            created_by=users["admin"].id,
        )
        session.add(merge)
        session.flush()
        session.add(PnMergeReservation(pn_id=source.id, merge_id=merge.id))
    refused = _post(client, delivery="22222222-2222-4222-8222-222222222222")
    assert refused.status_code == 409, refused.text
    with postgres_database.sessions() as session:
        sku = (
            session.query(SKU).join(PN).filter(PN.pn_norm == "MZ7LH960", SKU.grade == "good").one()
        )
        assert sku.qty_on_hand == 0
    with postgres_database.sessions.begin() as session:
        session.query(PnMergeReservation).delete()
    accepted = _post(client, delivery="22222222-2222-4222-8222-222222222222")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "applied"
    with postgres_database.sessions() as session:
        sku = (
            session.query(SKU).join(PN).filter(PN.pn_norm == "MZ7LH960", SKU.grade == "good").one()
        )
        assert sku.qty_on_hand == 1


def test_merged_pn_is_conflict_and_does_not_stock(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users)
    _login(client, users)
    with postgres_database.sessions.begin() as session:
        source = session.query(PN).filter(PN.pn_norm == "MZ7LH960").one()
        target = PN(
            pn_norm="MERGED-TGT",
            pn_display="MERGED-TGT",
            created_by=users["admin"].id,
            catalog_active=True,
        )
        session.add(target)
        session.flush()
        source.merged_into_id = target.id
    response = _post(client, delivery="33333333-3333-4333-8333-333333333333")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "conflict"
    with postgres_database.sessions() as session:
        sku = (
            session.query(SKU).join(PN).filter(PN.pn_norm == "MZ7LH960", SKU.grade == "good").one()
        )
        assert sku.qty_on_hand == 0


def test_concurrent_same_delivery_stocks_once(client, test_app, postgres_database, users):
    assert client.app is test_app
    _enable(test_app)
    _product(postgres_database, users)
    setup = TestClient(test_app)
    _login(setup, users)
    barrier = Barrier(2)
    delivery = "44444444-4444-4444-8444-444444444444"

    def post():
        local = TestClient(test_app)
        barrier.wait(timeout=10)
        return local.post(
            "/api/integrations/cycle/sell-intents",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "schemaVersion": 1,
                "deliveryId": delivery,
                "unitId": 7,
                "partId": 42,
                "conditionBucket": "good",
                "qty": 1,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [future.result(timeout=20) for future in (pool.submit(post), pool.submit(post))]
    assert [response.status_code for response in responses] == [200, 200]
    assert sorted(response.json()["status"] for response in responses) == ["applied", "unchanged"]
    with postgres_database.sessions() as session:
        sku = (
            session.query(SKU).join(PN).filter(PN.pn_norm == "MZ7LH960", SKU.grade == "good").one()
        )
        assert sku.qty_on_hand == 1
        assert session.query(StockTxn).count() == 1


def test_delivery_list_pages_past_the_first_fifty(client, test_app, postgres_database, users):
    _enable(test_app)
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    base = now_utc()
    with postgres_database.sessions.begin() as session:
        for index in range(51):
            session.add(
                CycleSellDelivery(
                    delivery_id=uuid4(),
                    unit_id=index + 1,
                    part_id=7 if index == 0 else 42,
                    condition_bucket="good",
                    qty=1,
                    stock_applied=False,
                    status="blocked",
                    block_code="missing_operator",
                    created_at=base + timedelta(seconds=index),
                )
            )
    second = client.get("/api/cycle-sell/deliveries", params={"page": 2, "page_size": 50})
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["total"] == 51
    assert body["page"] == 2
    assert len(body["items"]) == 1
    assert body["items"][0]["part_id"] == 7


def test_unknown_part_does_not_create_a_product(client, test_app, postgres_database, users):
    _enable(test_app)
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    client.put("/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)})
    response = _post(client)
    assert response.json()["status"] == "blocked"
    assert response.json()["blockCode"] == "missing_catalog_identity"
    with postgres_database.sessions() as session:
        assert session.query(PN).count() == 0
        assert session.query(StockTxn).count() == 0
