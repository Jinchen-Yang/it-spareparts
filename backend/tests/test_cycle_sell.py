"""维修入库：直接可买，流水来源是维修，闲管家模块不发网络。"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.catalog_import_models import CatalogPartLink
from app.cycle_sell_models import CycleSellDelivery, CycleSellListing, CycleSellSetting
from app.inventory_models import StockTxn
from app.models import PN, SKU, AliasMerge, PnMergeReservation, now_utc
from app.services.xianguanjia import HeldPublisher

EXAMPLES_PATH = (
    Path(__file__).resolve().parents[2] / "docs/integrations/cycle-sell-intent-v2-examples.json"
)
EXAMPLES = json.loads(EXAMPLES_PATH.read_text())
EXAMPLE_CASES = {case["id"]: case for case in EXAMPLES["cases"]}
RECEIPT_KEYS = EXAMPLES["receiptKeys"]

TOKEN = "cycle-sell-test-token-value-0032b"
pytestmark = pytest.mark.postgres


def _enable(app):
    app.state.settings.cycle_sell_token_sha256 = SecretStr(
        hashlib.sha256(TOKEN.encode()).hexdigest()
    )


def _product(database, users, name="MZ7LH960", part_id=42):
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
                part_id=part_id,
                pn_id=pn_id,
                pn_std=name,
                status="active",
                merged_into_part_id=None,
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
    return pn_id


def _post_json(client, body, *, token=TOKEN):
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return client.post("/api/integrations/cycle/sell-intents", headers=headers, json=body)


def _delivery_count(database):
    with database.sessions() as session:
        return session.query(CycleSellDelivery).count()


def _saved(database, delivery_id):
    with database.sessions() as session:
        row = session.get(CycleSellDelivery, UUID(delivery_id))
        if row is None:
            return None
        return {
            "qty": row.qty,
            "schema_version": row.schema_version,
            "stock_applied": row.stock_applied,
            "status": row.status,
            "block_code": row.block_code,
            "unit_id": row.unit_id,
            "part_id": row.part_id,
            "condition_bucket": row.condition_bucket,
        }


def _on_hand(database, name, grade="good"):
    with database.sessions() as session:
        return (
            session.query(SKU)
            .join(PN)
            .filter(PN.pn_norm == name, SKU.grade == grade)
            .one()
            .qty_on_hand
        )


def _clear_operator(database):
    with database.sessions.begin() as session:
        row = session.get(CycleSellSetting, 1)
        if row is not None:
            row.operator_user_id = None


def _reserve(database, users, name):
    with database.sessions.begin() as session:
        source = session.query(PN).filter(PN.pn_norm == name).one()
        target = PN(
            pn_norm=f"{name}-TGT-{uuid4().hex[:8]}",
            pn_display=name,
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
        return str(merge.id)


def _clear_reservations(database):
    with database.sessions.begin() as session:
        session.query(PnMergeReservation).delete()


def _assert_example(response, case):
    assert response.status_code == case["httpStatus"], response.text
    body = response.json()
    if case["id"] == "merge_409_retryable":
        assert body["detail"]["message"] == case["responseBody"]["detail"]["message"]
        assert set(body["detail"]) == {"message", "merge_id"}
        UUID(body["detail"]["merge_id"])
    else:
        assert body == case["responseBody"]
    if case["httpStatus"] == 200:
        assert list(body) == RECEIPT_KEYS
    for key, value in case.get("responseHeaders", {}).items():
        assert response.headers[key.lower()] == value
    return body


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


def test_cycle_sell_token_stays_empty_by_default(monkeypatch):
    monkeypatch.delenv("CYCLE_SELL_TOKEN_SHA256", raising=False)
    from app.config import Settings

    settings = Settings()
    assert settings.cycle_sell_token_sha256.get_secret_value() == ""
    assert "shop_cycle_sell_enabled" not in Settings.model_fields
    assert "cycle_sell_token" not in Settings.model_fields


def test_examples_match_the_real_endpoint(client, test_app, postgres_database, users):
    _enable(test_app)
    rejected = _post_json(client, EXAMPLE_CASES["validation_422"]["request"])
    _assert_example(rejected, EXAMPLE_CASES["validation_422"])
    assert _delivery_count(postgres_database) == 0

    bad = EXAMPLE_CASES["conflict_v2_bad"]
    first_bad = _post_json(client, bad["request"])
    _assert_example(first_bad, bad)
    replay_bad = _post_json(client, bad["request"])
    _assert_example(replay_bad, bad)
    with postgres_database.sessions() as session:
        assert session.query(PN).count() == 0
        assert session.query(StockTxn).count() == 0
        assert session.query(CycleSellListing).count() == 0
    saved_bad = _saved(postgres_database, bad["request"]["deliveryId"])
    assert saved_bad["status"] == "conflict"
    assert saved_bad["stock_applied"] is False
    assert saved_bad["block_code"] is None
    assert test_app.state.listing_publisher.calls == []

    _product(postgres_database, users, name="PART-101", part_id=101)
    _login(client, users)
    still_bad = _post_json(client, bad["request"])
    _assert_example(still_bad, bad)
    assert _on_hand(postgres_database, "PART-101", "good") == 0
    assert _on_hand(postgres_database, "PART-101", "bad") == 0
    with postgres_database.sessions() as session:
        assert (
            session.query(CycleSellListing)
            .filter_by(part_id=101, condition_bucket="bad")
            .count()
            == 0
        )

    applied = EXAMPLE_CASES["applied"]
    first = _post_json(client, applied["request"])
    _assert_example(first, applied)
    assert _on_hand(postgres_database, "PART-101") == 5
    unchanged = EXAMPLE_CASES["unchanged"]
    second = _post_json(client, unchanged["request"])
    _assert_example(second, unchanged)
    assert _on_hand(postgres_database, "PART-101") == 5
    assert len(test_app.state.listing_publisher.calls) == 1
    assert test_app.state.listing_publisher.calls[0].qty == 5

    missing = EXAMPLE_CASES["blocked_missing_catalog_identity"]
    blocked = _post_json(client, missing["request"])
    _assert_example(blocked, missing)
    replay_missing = _post_json(client, missing["request"])
    _assert_example(replay_missing, missing)
    with postgres_database.sessions() as session:
        assert session.query(PN).count() == 1
        assert session.query(StockTxn).count() == 1

    _clear_operator(postgres_database)
    waiting = EXAMPLE_CASES["blocked_missing_operator"]
    no_operator = _post_json(client, waiting["request"])
    _assert_example(no_operator, waiting)
    replay_waiting = _post_json(client, waiting["request"])
    _assert_example(replay_waiting, waiting)
    assert replay_waiting.json()["status"] == "blocked"
    assert _on_hand(postgres_database, "PART-101") == 5

    _login(client, users)
    assert _on_hand(postgres_database, "PART-101") == 10
    filled = _post_json(client, waiting["request"])
    assert filled.status_code == 200
    assert filled.json()["status"] == "unchanged"

    merging = EXAMPLE_CASES["merge_409_retryable"]
    before = _on_hand(postgres_database, "PART-101")
    merge_ids = []
    for _ in range(2):
        merge_ids.append(_reserve(postgres_database, users, "PART-101"))
        refused = _post_json(client, merging["request"])
        body = _assert_example(refused, merging)
        merge_ids.append(body["detail"]["merge_id"])
        assert _saved(postgres_database, merging["request"]["deliveryId"]) is None
        assert _on_hand(postgres_database, "PART-101") == before
        _clear_reservations(postgres_database)
    assert merge_ids[1] != merge_ids[3]
    accepted = _post_json(client, merging["request"])
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "applied"
    assert _on_hand(postgres_database, "PART-101") == before + 5

    legacy = EXAMPLE_CASES["applied_v1"]
    v1 = _post_json(client, legacy["request"])
    _assert_example(v1, legacy)
    assert _on_hand(postgres_database, "PART-101") == before + 6


def test_invalid_qty_is_422_and_stores_nothing(client, test_app, postgres_database, users):
    _enable(test_app)
    base = {
        "schemaVersion": 2,
        "deliveryId": str(uuid4()),
        "unitId": 42,
        "partId": 101,
        "conditionBucket": "good",
    }
    for qty in (0, 1001, "4"):
        response = _post_json(client, {**base, "deliveryId": str(uuid4()), "qty": qty})
        assert response.status_code == 422, response.text
    v1 = _post_json(
        client,
        {**base, "schemaVersion": 1, "deliveryId": str(uuid4()), "qty": 2},
    )
    assert v1.status_code == 422, v1.text
    assert _delivery_count(postgres_database) == 0
    with postgres_database.sessions() as session:
        assert session.query(PN).count() == 0

    _product(postgres_database, users, name="V1-ONE", part_id=101)
    _login(client, users)
    accepted = _post_json(
        client,
        {**base, "schemaVersion": 1, "deliveryId": str(uuid4()), "qty": 1},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "applied"
    assert accepted.json()["schemaVersion"] == 1
    assert _on_hand(postgres_database, "V1-ONE") == 1


def test_v2_replay_stocks_once_and_keeps_the_repair_ledger(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="REPLAY", part_id=101)
    _login(client, users)
    delivery = str(uuid4())
    body = {
        "schemaVersion": 2,
        "deliveryId": delivery,
        "unitId": 42,
        "partId": 101,
        "conditionBucket": "good",
        "qty": 5,
    }
    assert _post_json(client, body).json()["status"] == "applied"
    assert _post_json(client, body).json()["status"] == "unchanged"
    assert len(test_app.state.listing_publisher.calls) == 1
    with postgres_database.sessions() as session:
        sku = session.query(SKU).join(PN).filter(PN.pn_norm == "REPLAY", SKU.grade == "good").one()
        assert sku.qty_on_hand == 5
        txn = session.query(StockTxn).one()
        assert txn.kind == "in"
        assert txn.qty == 5
        assert txn.external_reference == delivery
        assert txn.reason == "维修循环入库"
        assert txn.origin == {"source": "维修"}
        sku_id = sku.id
    ledger = client.get(f"/api/sku/{sku_id}/ledger")
    assert ledger.status_code == 200, ledger.text
    item = ledger.json()["items"][0]
    assert item["reason"] == "维修循环入库"
    assert item["qty"] == 5
    assert item["operator_id"] == str(users["admin"].id)
    assert "origin" not in item
    assert "external_reference" not in item


def test_qty_above_one_is_buyable_and_held_without_outbound_http(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="FOUR", part_id=101)
    _login(client, users)
    assert isinstance(test_app.state.listing_publisher, HeldPublisher)
    first = _post_json(
        client,
        {
            "schemaVersion": 2,
            "deliveryId": str(uuid4()),
            "unitId": 8,
            "partId": 101,
            "conditionBucket": "good",
            "qty": 4,
        },
    )
    assert first.json()["status"] == "applied"
    second = _post_json(
        client,
        {
            "schemaVersion": 2,
            "deliveryId": str(uuid4()),
            "unitId": 9,
            "partId": 101,
            "conditionBucket": "good",
            "qty": 3,
        },
    )
    assert second.json()["status"] == "applied"
    assert _on_hand(postgres_database, "FOUR") == 7
    assert [call.qty for call in test_app.state.listing_publisher.calls] == [4, 3]
    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.status == "buyable"
        assert listing.publish_status == "held"
        txn = session.query(StockTxn).filter(StockTxn.qty == 4).one()
        assert txn.kind == "in"
        assert txn.reason == "维修循环入库"
        assert txn.origin["source"] == "维修"


def test_changed_identity_conflicts_and_keeps_the_saved_qty(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="IDENTITY", part_id=101)
    _login(client, users)
    delivery = str(uuid4())
    original = {
        "schemaVersion": 2,
        "deliveryId": delivery,
        "unitId": 42,
        "partId": 101,
        "conditionBucket": "good",
        "qty": 4,
    }
    assert _post_json(client, original).json()["status"] == "applied"
    changed_qty = _post_json(client, {**original, "qty": 9})
    assert changed_qty.status_code == 200
    assert changed_qty.json()["status"] == "conflict"
    assert changed_qty.json()["blockCode"] is None
    assert list(changed_qty.json()) == RECEIPT_KEYS
    changed_version = _post_json(client, {**original, "schemaVersion": 1, "qty": 1})
    assert changed_version.json()["status"] == "conflict"
    assert changed_version.json()["blockCode"] is None
    saved = _saved(postgres_database, delivery)
    assert saved["qty"] == 4
    assert saved["schema_version"] == 2
    assert saved["stock_applied"] is True
    assert _on_hand(postgres_database, "IDENTITY") == 4
    with postgres_database.sessions() as session:
        assert session.query(StockTxn).count() == 1


def test_unknown_v2_part_does_not_create_a_product(client, test_app, postgres_database, users):
    _enable(test_app)
    _login(client, users)
    response = _post_json(client, EXAMPLE_CASES["blocked_missing_catalog_identity"]["request"])
    _assert_example(response, EXAMPLE_CASES["blocked_missing_catalog_identity"])
    with postgres_database.sessions() as session:
        assert session.query(PN).count() == 0
        assert session.query(SKU).count() == 0
        assert session.query(StockTxn).count() == 0
        assert session.query(CycleSellListing).count() == 0


def test_v2_scrap_stays_conflict_and_never_stocks(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users, name="SCRAP", part_id=101)
    with postgres_database.sessions.begin() as session:
        sku = session.query(SKU).join(PN).filter(PN.pn_norm == "SCRAP", SKU.grade == "good").one()
        sku.qty_on_hand = 2
        bad = session.query(SKU).join(PN).filter(PN.pn_norm == "SCRAP", SKU.grade == "bad").one()
        bad.qty_on_hand = 1
    _login(client, users)
    body = EXAMPLE_CASES["conflict_v2_bad"]["request"]
    first = _post_json(client, body)
    second = _post_json(client, body)
    _assert_example(first, EXAMPLE_CASES["conflict_v2_bad"])
    _assert_example(second, EXAMPLE_CASES["conflict_v2_bad"])
    assert _on_hand(postgres_database, "SCRAP", "good") == 2
    assert _on_hand(postgres_database, "SCRAP", "bad") == 1
    assert test_app.state.listing_publisher.calls == []
    with postgres_database.sessions() as session:
        assert session.query(StockTxn).count() == 0
        assert session.query(CycleSellListing).count() == 0


def test_v1_bad_still_stocks_the_bad_sku(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users, name="V1-BAD", part_id=77)
    _login(client, users)
    response = _post_json(
        client,
        {
            "schemaVersion": 1,
            "deliveryId": str(uuid4()),
            "unitId": 7,
            "partId": 77,
            "conditionBucket": "bad",
            "qty": 1,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "applied"
    assert response.json()["schemaVersion"] == 1
    assert _on_hand(postgres_database, "V1-BAD", "bad") == 1
    assert _on_hand(postgres_database, "V1-BAD", "good") == 0


def test_empty_or_wrong_token_stores_nothing(client, test_app, postgres_database):
    body = EXAMPLE_CASES["applied"]["request"]
    disabled = _post_json(client, body, token=None)
    assert disabled.status_code == 404
    assert disabled.json()["detail"] == "not_enabled"
    still_disabled = _post_json(client, {**body, "recordId": str(uuid4())}, token=None)
    assert still_disabled.status_code == 404
    assert still_disabled.json()["detail"] == "not_enabled"
    _enable(test_app)
    wrong = _post_json(client, body, token="wrong-cycle-token-value-not-the-real-one")
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "credential_invalid"
    assert wrong.headers["www-authenticate"] == "Bearer"
    assert _delivery_count(postgres_database) == 0


def test_missing_operator_then_save_stocks_that_qty(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users, name="WAIT", part_id=101)
    body = {
        "schemaVersion": 2,
        "deliveryId": str(uuid4()),
        "unitId": 42,
        "partId": 101,
        "conditionBucket": "good",
        "qty": 4,
    }
    blocked = _post_json(client, body)
    assert blocked.json() == {
        "schemaVersion": 2,
        "deliveryId": body["deliveryId"],
        "unitId": 42,
        "partId": 101,
        "status": "blocked",
        "blockCode": "missing_operator",
    }
    assert _post_json(client, body).json()["status"] == "blocked"
    assert _on_hand(postgres_database, "WAIT") == 0
    assert test_app.state.listing_publisher.calls == []
    _login(client, users)
    assert _on_hand(postgres_database, "WAIT") == 4
    replay = _post_json(client, body)
    assert replay.json()["status"] == "unchanged"
    assert test_app.state.listing_publisher.calls[0].qty == 4
    with postgres_database.sessions() as session:
        listing = session.query(CycleSellListing).one()
        assert listing.status == "buyable"
        assert listing.publish_status == "held"
        txn = session.query(StockTxn).one()
        assert txn.qty == 4
        assert txn.kind == "in"


def test_saving_operator_stocks_each_waiting_row_and_skips_scrap(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="BATCH", part_id=101)
    smaller = "11111111-1111-4111-8111-111111111111"
    larger = "22222222-2222-4222-8222-222222222222"
    for delivery, qty in ((larger, 2), (smaller, 4)):
        response = _post_json(
            client,
            {
                "schemaVersion": 2,
                "deliveryId": delivery,
                "unitId": 42,
                "partId": 101,
                "conditionBucket": "good",
                "qty": qty,
            },
        )
        assert response.json()["blockCode"] == "missing_operator"
    scrap = _post_json(
        client,
        {
            "schemaVersion": 2,
            "deliveryId": str(uuid4()),
            "unitId": 43,
            "partId": 101,
            "conditionBucket": "bad",
            "qty": 3,
        },
    )
    assert scrap.json()["status"] == "conflict"
    _login(client, users)
    assert _on_hand(postgres_database, "BATCH", "good") == 6
    assert _on_hand(postgres_database, "BATCH", "bad") == 0
    assert [call.qty for call in test_app.state.listing_publisher.calls] == [4, 2]
    assert _saved(postgres_database, scrap.json()["deliveryId"])["stock_applied"] is False
    assert _post_json(
        client,
        {
            "schemaVersion": 2,
            "deliveryId": smaller,
            "unitId": 42,
            "partId": 101,
            "conditionBucket": "good",
            "qty": 4,
        },
    ).json()["status"] == "unchanged"


def test_saving_operator_rolls_back_when_a_waiting_row_is_merging(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="OPEN", part_id=101)
    _product(postgres_database, users, name="HELD", part_id=303)
    for part_id, qty in ((101, 4), (303, 2)):
        response = _post_json(
            client,
            {
                "schemaVersion": 2,
                "deliveryId": str(uuid4()),
                "unitId": 42,
                "partId": part_id,
                "conditionBucket": "good",
                "qty": qty,
            },
        )
        assert response.json()["blockCode"] == "missing_operator"
    _reserve(postgres_database, users, "HELD")
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    refused = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["message"] == "该 PN 正在合并，完成或取消后才能修改"
    assert client.get("/api/cycle-sell/settings").json()["operator_user_id"] is None
    assert _on_hand(postgres_database, "OPEN") == 0
    assert _on_hand(postgres_database, "HELD") == 0
    with postgres_database.sessions() as session:
        rows = session.query(CycleSellDelivery).all()
        assert len(rows) == 2
        assert {row.block_code for row in rows} == {"missing_operator"}
        assert {row.stock_applied for row in rows} == {False}
    _clear_reservations(postgres_database)
    saved = client.put(
        "/api/cycle-sell/settings", json={"operator_user_id": str(users["admin"].id)}
    )
    assert saved.status_code == 200, saved.text
    assert _on_hand(postgres_database, "OPEN") == 4
    assert _on_hand(postgres_database, "HELD") == 2


def test_blocked_catalog_replay_applies_once_the_link_exists(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _login(client, users)
    body = {
        "schemaVersion": 2,
        "deliveryId": str(uuid4()),
        "unitId": 42,
        "partId": 202,
        "conditionBucket": "good",
        "qty": 5,
    }
    assert _post_json(client, body).json()["blockCode"] == "missing_catalog_identity"
    assert _post_json(client, body).json()["status"] == "blocked"
    _product(postgres_database, users, name="LATER", part_id=202)
    applied = _post_json(client, body)
    assert applied.json()["status"] == "applied"
    assert _post_json(client, body).json()["status"] == "unchanged"
    assert _on_hand(postgres_database, "LATER") == 5
    with postgres_database.sessions() as session:
        assert session.query(StockTxn).count() == 1


def test_concurrent_v2_delivery_stocks_once(client, test_app, postgres_database, users):
    _enable(test_app)
    _product(postgres_database, users, name="RACE", part_id=101)
    setup = TestClient(test_app)
    _login(setup, users)
    barrier = Barrier(2)
    delivery = str(uuid4())

    def post():
        local = TestClient(test_app)
        barrier.wait(timeout=10)
        return local.post(
            "/api/integrations/cycle/sell-intents",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "schemaVersion": 2,
                "deliveryId": delivery,
                "unitId": 42,
                "partId": 101,
                "conditionBucket": "good",
                "qty": 6,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [future.result(timeout=20) for future in (pool.submit(post), pool.submit(post))]
    assert [response.status_code for response in responses] == [200, 200]
    assert sorted(response.json()["status"] for response in responses) == ["applied", "unchanged"]
    assert _on_hand(postgres_database, "RACE") == 6
    with postgres_database.sessions() as session:
        txn = session.query(StockTxn).one()
        assert txn.qty == 6
        assert txn.external_reference == delivery


def test_two_deliveries_add_up_and_a_conflict_does_not_roll_the_other_back(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="SUM", part_id=101)
    _login(client, users)
    first_id = str(uuid4())
    second_id = str(uuid4())
    first = {
        "schemaVersion": 2,
        "deliveryId": first_id,
        "unitId": 1,
        "partId": 101,
        "conditionBucket": "good",
        "qty": 3,
    }
    second = {**first, "deliveryId": second_id, "unitId": 2, "qty": 5}
    assert _post_json(client, first).json()["status"] == "applied"
    assert _post_json(client, second).json()["status"] == "applied"
    assert _on_hand(postgres_database, "SUM") == 8
    conflict = _post_json(client, {**first, "qty": 9})
    assert conflict.json()["status"] == "conflict"
    assert _on_hand(postgres_database, "SUM") == 8
    assert _saved(postgres_database, first_id)["qty"] == 3
    assert _saved(postgres_database, second_id)["stock_applied"] is True
    with postgres_database.sessions() as session:
        assert session.query(StockTxn).count() == 2


def test_merge_reservation_still_rolls_back_a_v2_delivery(
    client, test_app, postgres_database, users
):
    _enable(test_app)
    _product(postgres_database, users, name="MERGE-V2", part_id=101)
    _login(client, users)
    _reserve(postgres_database, users, "MERGE-V2")
    delivery = str(uuid4())
    body = {
        "schemaVersion": 2,
        "deliveryId": delivery,
        "unitId": 42,
        "partId": 101,
        "conditionBucket": "good",
        "qty": 5,
    }
    refused = _post_json(client, body)
    assert refused.status_code == 409
    assert refused.json()["detail"]["message"] == "该 PN 正在合并，完成或取消后才能修改"
    assert _saved(postgres_database, delivery) is None
    assert _on_hand(postgres_database, "MERGE-V2") == 0
    _clear_reservations(postgres_database)
    accepted = _post_json(client, body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "applied"
    assert _on_hand(postgres_database, "MERGE-V2") == 5


def test_admin_list_shows_qty_and_staff_cannot_open_cycle_admin(
    client, test_app, postgres_database, users, login_client
):
    _enable(test_app)
    _product(postgres_database, users, name="ADMIN-QTY", part_id=101)
    _login(client, users)
    posted = _post_json(
        client,
        {
            "schemaVersion": 2,
            "deliveryId": str(uuid4()),
            "unitId": 42,
            "partId": 101,
            "conditionBucket": "good",
            "qty": 4,
        },
    )
    assert posted.json()["status"] == "applied"
    rows = client.get("/api/cycle-sell/deliveries")
    assert rows.status_code == 200
    assert rows.json()["items"][0]["qty"] == 4
    assert rows.headers["cache-control"] == "no-store"
    staff = login_client("staff")
    assert staff.get("/api/cycle-sell/deliveries").status_code == 403
    assert staff.get("/api/cycle-sell/settings").status_code == 403
    assert (
        staff.put(
            "/api/cycle-sell/settings", json={"operator_user_id": str(users["staff"].id)}
        ).status_code
        == 403
    )
    assert (
        staff.put(
            "/api/cycle-sell/price",
            json={"part_id": 101, "condition_bucket": "good", "list_price_cents": 100},
        ).status_code
        == 403
    )


def test_product_responses_do_not_expose_cycle_or_repair_fields(
    login_client, postgres_database, users
):
    pn_id = _product(postgres_database, users, name="PUBLIC", part_id=101)
    staff = login_client("staff")
    listed = staff.get("/api/pn", params={"stock": "all"})
    detail = staff.get(f"/api/pn/{pn_id}")
    assert listed.status_code == 200, listed.text
    assert detail.status_code == 200, detail.text
    forbidden = {
        "delivery_id",
        "deliveryId",
        "supplier",
        "vendor",
        "residual",
        "residual_value",
        "salvage_value",
        "repair_history",
        "repairHistory",
        "customer",
        "project",
        "sn",
        "serial_number",
        "供应商",
        "残值",
        "修理史",
    }

    def keys_of(value, found):
        if isinstance(value, dict):
            found.update(value)
            for item in value.values():
                keys_of(item, found)
        elif isinstance(value, list):
            for item in value:
                keys_of(item, found)

    for response in (listed, detail):
        found = set()
        keys_of(response.json(), found)
        assert found.isdisjoint(forbidden)
        for word in ("供应商", "残值", "修理史"):
            assert word not in response.text


def test_cycle_routes_do_not_include_reversal_or_itsp_callbacks(client):
    paths = client.get("/api/openapi.json").json()["paths"]
    assert "/api/integrations/cycle/sell-intents" in paths
    assert not any(
        token in path
        for path in paths
        for token in ("reversal", "mark-sold", "revert-sold", "requeue")
    )
