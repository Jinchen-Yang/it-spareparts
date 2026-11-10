"""维修入库：直接可买，流水来源是维修，闲管家模块不发网络。"""

import hashlib
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.catalog_import_models import CatalogPartLink
from app.inventory_models import StockTxn
from app.models import PN, SKU, now_utc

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
