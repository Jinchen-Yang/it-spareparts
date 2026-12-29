"""管理员人工核对只读原店商品，原任务和审计同事务落地。"""

from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_xgj_inventory import CREATE, INVENTORY_PATH, _seed_inventory

from app.config import Settings
from app.cycle_sell_models import CycleSellListing
from app.models import PN, AuditLog, now_utc
from app.xgj.open_api import OpenApi, OpenApiError
from app.xianguanjia_models import XgjPublishJob


@pytest.fixture
def uncertain(login_client, postgres_settings, postgres_database, users, monkeypatch):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    monkeypatch.setattr(postgres_settings, "xgj_open_api_read_enabled", True)
    monkeypatch.setattr(postgres_settings, "xgj_open_api_app_key", SecretStr("test"))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_app_secret", SecretStr("test"))
    sku_id = _seed_inventory(postgres_database, users)
    admin = login_client()
    url = f"{INVENTORY_PATH}/{sku_id}"
    response = admin.post(f"{url}/publish", json=CREATE)
    assert response.status_code == 202, response.text
    job_id = UUID(response.json()["job_id"])
    sessions = postgres_database.sessions
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.status = "failed"
        job.attempts = 1
        job.finished_at = now_utc()
        job.result = {"phase": "creating", "needs_review": True}
        job.error = "创建结果未知"
        snapshot = job.request
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["review_job_id"] == str(job_id)
    payload = {
        "shop": "test-shop",
        "job_id": str(job_id),
        "expected_revision": row["listing_revision"],
        "outcome": "verify",
        "product_id": "43",
        "reason": "已核实商家编码与原店铺",
    }
    detail = {
        "product_id": 43,
        "outer_id": str(sku_id),
        "product_status": 22,
        "stock": snapshot["qty"],
        "price": snapshot["list_price_cents"],
        "publish_shop": [
            {
                "user_name": "test-shop",
                "item_id": 79,
                "status": 1,
                "title": snapshot["title"],
                "content": snapshot["content"],
            }
        ],
    }
    provider = Mock(return_value=detail)
    monkeypatch.setattr(OpenApi, "post", provider)
    return admin, f"{url}/review", payload, provider, sessions


@pytest.mark.parametrize(
    ("state", "job_status", "listing_status"),
    [(22, "done", "published"), (21, "failed", "draft"), (31, "failed", "offline")],
)
def test_verified_product_is_recorded_without_new_writes(
    uncertain, users, state, job_status, listing_status
):
    admin, url, payload, provider, sessions = uncertain
    provider.return_value["product_status"] = state
    response = admin.post(url, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == job_status
    assert admin.post(url, json=payload).status_code == 409
    provider.assert_called_once_with("product/detail", {"product_id": 43})
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        assert listing.external_listing_id == "43"
        assert listing.publish_status == listing_status
        assert listing.publish_detail["request"] == job.request
        assert job.result["needs_review"] is False
        audit = session.scalars(
            select(AuditLog).where(AuditLog.action == "xgj.listing_review")
        ).one()
        assert audit.actor_id == users["admin"].id
        assert audit.entity_id == job.id
        assert audit.detail["reason"] == payload["reason"]
        assert audit.detail["previous_error"] == "创建结果未知"


def test_not_created_requires_human_confirmation_and_fresh_revision(uncertain, login_client):
    admin, url, payload, provider, sessions = uncertain
    payload.update(outcome="not_created", product_id=None)
    assert login_client("staff").post(url, json=payload).status_code == 403
    assert admin.post(url, json={**payload, "reason": "  "}).status_code == 422
    assert admin.post(url, json={**payload, "job_id": str(uuid4())}).status_code == 409
    assert admin.post(url, json={**payload, "shop": "other-shop"}).status_code == 409
    assert admin.post(url, json=payload).status_code == 200
    provider.assert_not_called()
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["state"] == "failed" and row["review_job_id"] is None
    assert row["listing_revision"] != payload["expected_revision"]
    with sessions() as session:
        assert len(session.scalars(select(XgjPublishJob)).all()) == 1
    result = admin.post(
        url.removesuffix("/review") + "/publish",
        json={**CREATE, "expected_revision": row["listing_revision"]},
    )
    assert result.status_code == 202, result.text


def test_mismatched_or_incomplete_remote_records_stay_blocked(uncertain):
    admin, url, payload, provider, sessions = uncertain
    detail = provider.return_value
    shop = detail["publish_shop"][0]
    for changes in (
        {"product_id": 999},
        {"outer_id": str(uuid4())},
        {"price": 777},
        {"publish_shop": [{**shop, "user_name": "other-shop"}]},
        {"publish_shop": [{**shop, "title": "其他商品"}]},
        {"publish_shop": [shop, shop]},
    ):
        provider.return_value = {**detail, **changes}
        assert admin.post(url, json=payload).status_code in (409, 502)
    provider.side_effect = OpenApiError("offline")
    assert admin.post(url, json=payload).status_code == 502
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        assert job.result["needs_review"]
        assert session.get(CycleSellListing, job.listing_id).external_listing_id is None
        assert not session.scalar(select(AuditLog).where(AuditLog.entity_id == job.id))


def test_remote_read_cannot_overwrite_concurrent_change(uncertain):
    admin, url, payload, provider, sessions = uncertain

    def read_detail(*_):
        with sessions.begin() as session:
            job = session.get(XgjPublishJob, UUID(payload["job_id"]))
            listing = session.get(CycleSellListing, job.listing_id, with_for_update=True)
            listing.updated_at = now_utc()
            listing.external_listing_id = "888"
        return provider.return_value

    provider.side_effect = read_detail
    assert admin.post(url, json=payload).status_code == 409
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["state"] == "needs_review"
    assert row["external_listing_id"] == "888"
    payload.update(expected_revision=row["listing_revision"])
    assert admin.post(url, json=payload).status_code == 409
    assert (
        admin.post(url, json={**payload, "outcome": "not_created", "product_id": None}).status_code
        == 409
    )
    provider.assert_called_once()


def test_known_product_cannot_be_rebound_or_cleared_on_delist(uncertain):
    admin, url, payload, provider, sessions = uncertain
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        session.get(PN, listing.pn_id).catalog_active = False
        listing.publish_status = "published"
        listing.external_listing_id = "43"
        listing.publish_detail = {"request": job.request, "result": {"item_id": "79"}}
        job.action = "delist"
        job.request = {
            "route": job.request["route"],
            "shop": job.request["shop"],
            "outer_id": job.request["outer_id"],
            "product_id": "43",
        }
        job.result = {"phase": "wait_delist", "external_listing_id": "43", "needs_review": True}
    payload["expected_revision"] = admin.get(INVENTORY_PATH).json()["items"][0]["listing_revision"]
    missing = {**payload, "outcome": "not_created", "product_id": None}
    assert admin.post(url, json=missing).status_code == 409
    assert admin.post(url, json={**payload, "product_id": "99"}).status_code == 409
    provider.assert_not_called()
    assert admin.post(url, json=payload).status_code == 409
    provider.return_value["product_status"] = 31
    response = admin.post(url, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "offline"
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        assert job.status == "done" and not job.result["needs_review"]
        assert session.get(CycleSellListing, job.listing_id).publish_status == "offline"


def test_product_bound_to_another_shop_rolls_back_audit_and_job(uncertain):
    admin, url, payload, provider, sessions = uncertain
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        session.add(
            CycleSellListing(
                pn_id=listing.pn_id,
                sku_id=listing.sku_id,
                condition_bucket=listing.condition_bucket,
                shop_login="another-shop",
                external_listing_id="43",
            )
        )
    assert admin.post(url, json=payload).status_code == 409
    provider.assert_called_once_with("product/detail", {"product_id": 43})
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        assert job.status == "failed" and job.result["needs_review"]
        assert not session.get(CycleSellListing, job.listing_id).external_listing_id
        assert not session.scalar(select(AuditLog).where(AuditLog.entity_id == job.id))


@pytest.mark.parametrize("status", [21, 31])
def test_relist_edit_confirms_new_price_and_quantity_but_preserves_original_copy(uncertain, status):
    admin, url, payload, provider, sessions = uncertain
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        listing.publish_status = "offline"
        listing.external_listing_id = "43"
        listing.list_price_cents = 100
        original = {**job.request, "qty": 1, "list_price_cents": 100}
        listing.publish_detail = {"request": original}
        job.request = {
            **job.request,
            "mode": "relist",
            "qty": 2,
            "list_price_cents": 200,
            "product_id": "43",
            "image_keys": [],
        }
        job.result = {
            "phase": "wait_relist_edit",
            "external_listing_id": "43",
            "needs_review": True,
        }
    payload["expected_revision"] = admin.get(INVENTORY_PATH).json()["items"][0]["listing_revision"]
    provider.return_value.update(stock=2, price=200, product_status=status)
    response = admin.post(url, json=payload)
    assert response.status_code == 200, response.text
    with sessions() as session:
        job = session.get(XgjPublishJob, UUID(payload["job_id"]))
        listing = session.get(CycleSellListing, job.listing_id)
        assert listing.list_price_cents == 200 and not job.result["needs_review"]
        assert listing.publish_detail["request"] == {**original, "qty": 2, "list_price_cents": 200}
