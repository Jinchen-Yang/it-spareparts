"""无商品号且缺少阶段的回执只能留证交接，不得重发或人工改绑。"""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
import test_xgj_publish_review as review_cases
from sqlalchemy import select
from test_xgj_inventory import CREATE, INVENTORY_PATH

from app.api.xgj_batch import batch_results
from app.cycle_sell_models import CycleSellListing
from app.models import AuditLog
from app.xgj.listing_offer import queue_sold_out
from app.xgj.open_api import OpenApi
from app.xgj.open_worker import process_one
from app.xgj.publish_queue import LeaseLost, claim, defer_failure, finish, record_step
from app.xgj.publish_receipts import ReceiptState, classify
from app.xianguanjia_models import XgjPublishJob

uncertain = review_cases.uncertain


@pytest.mark.parametrize(
    "receipt",
    [
        pytest.param({"polls": 1, "trace": "sample"}, id="missing-phase"),
        pytest.param(["unparsed", "sample"], id="invalid-format"),
        pytest.param({"phase": ["wait_publish"]}, id="nonempty-array"),
        pytest.param({"phase": {"previous": "creating"}}, id="nonempty-object"),
        pytest.param({"phase": "legacy_unknown"}, id="unknown-phase"),
        pytest.param({"phase": "wait_publish"}, id="missing-product"),
        pytest.param({"phase": "creating", "review_outcome": "not_created"}, id="early-outcome"),
        pytest.param({"phase": "creating", "dead_letter": True}, id="premature-dead-letter"),
    ],
)
def test_quarantine_preserves_evidence_and_blocks_review_and_resend(
    uncertain, postgres_settings, receipt
):
    admin, url, payload, provider, sessions = uncertain
    job_id = UUID(payload["job_id"])
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        original_request = job.request
        assert original_request["product_id"] is None
        # 模拟领取前读到一份不完整的历史回执，实际隔离由 worker 完成。
        job.status = "queued"
        job.finished_at = job.error = None
        job.result = receipt
        assert classify(job) is ReceiptState.DAMAGED

    worker_api = Mock(spec=OpenApi)
    before = admin.get(INVENTORY_PATH).json()["items"][0]
    assert before["state"] == "needs_review"
    assert before["review_job_id"] == str(job_id)
    assert process_one(sessions, worker_api, postgres_settings) is None
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["state"] == "needs_review"
    assert row["review_job_id"] == str(job_id)
    assert row["external_listing_id"] is None
    revision = row["listing_revision"]
    payload = {**payload, "expected_revision": revision}
    for review in (payload, {**payload, "outcome": "not_created", "product_id": None}):
        response = admin.post(url, json=review)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "缺少原商品号，无法确认远端结果"

    retry = {**CREATE, "shop": payload["shop"], "expected_revision": revision}
    response = admin.post(url.removesuffix("/review") + "/publish", json=retry)
    assert response.status_code == 409, response.text
    assert "待核实的远端结果" in response.json()["detail"]
    assert process_one(sessions, worker_api, postgres_settings) is None
    worker_api.post.assert_not_called()
    provider.assert_not_called()

    with sessions() as session:
        job = session.scalars(select(XgjPublishJob)).one()
        assert job.id == job_id and job.request == original_request
        assert job.status == "failed" and job.finished_at and job.locked_until is None
        assert job.attempts == 1 and job.error
        assert classify(job) is ReceiptState.DAMAGED
        assert job.result["invalid_result"] == receipt
        assert job.result["dead_letter"] is True and job.result["needs_review"] is True
        listing = session.get(CycleSellListing, job.listing_id)
        assert listing.shop_login == payload["shop"] and listing.publish_status == "held"
        assert listing.external_listing_id is None
        assert not session.scalar(select(AuditLog).where(AuditLog.action == "xgj.listing_review"))


@pytest.mark.parametrize("outcome", ["verify", "not_created"])
def test_legitimate_review_stays_resolvable_after_quarantine(uncertain, outcome):
    admin, url, payload, provider, sessions = uncertain
    job_id = UUID(payload["job_id"])
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.status, job.finished_at = "queued", None
        assert classify(job) is ReceiptState.REVIEW

    assert claim(sessions) is None
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert job.status == "failed" and job.result["dead_letter"]
        assert "invalid_result" not in job.result and classify(job) is ReceiptState.REVIEW
    row = admin.get(INVENTORY_PATH).json()["items"][0]
    payload.update(outcome=outcome, expected_revision=row["listing_revision"])
    if outcome == "not_created":
        payload.pop("product_id")
    response = admin.post(url, json=payload)
    assert response.status_code == 200, response.text
    assert provider.call_count == (1 if outcome == "verify" else 0)
    with sessions() as session:
        job = session.get(XgjPublishJob, job_id)
        assert classify(job) is ReceiptState.NORMAL
        assert job.result["needs_review"] is False


@pytest.mark.parametrize("step", ["retry", "finish", "checkpoint"])
def test_held_lease_cannot_overwrite_newly_damaged_receipt(uncertain, step):
    _, _, payload, provider, sessions = uncertain
    job_id = UUID(payload["job_id"])
    with sessions.begin() as session:
        row = session.get(XgjPublishJob, job_id)
        row.status, row.result, row.finished_at = "queued", {}, None
    job = claim(sessions)
    receipt = {"phase": ["wait_publish"], "needs_review": False, "external_listing_id": "43"}
    with sessions.begin() as session:
        session.get(XgjPublishJob, job_id).result = receipt
    with pytest.raises(LeaseLost):
        if step == "retry":
            defer_failure(sessions, job)
        elif step == "checkpoint":
            record_step(sessions, job, {"phase": "creating"})
        else:
            finish(sessions, job, product_id=43, needs_review=False)
    assert claim(sessions) is None
    with sessions() as session:
        row = session.get(XgjPublishJob, job_id)
        assert row.status == "failed" and row.locked_until is None
        assert row.result["invalid_result"] == receipt
        assert row.result["dead_letter"] and row.result["needs_review"]
        assert session.get(CycleSellListing, row.listing_id).external_listing_id is None
    provider.assert_not_called()


@pytest.mark.parametrize(
    "receipt",
    [
        ["invalid"],
        {"phase": {"id": 1}, "needs_review": False},
        {"phase": "wait_other", "needs_review": True, "external_listing_id": "43"},
        {"phase": "wait_publish", "needs_review": True},
    ],
)
def test_failed_damage_blocks_manual_and_automatic_requeue_even_with_known_id(uncertain, receipt):
    admin, url, payload, provider, sessions = uncertain
    job_id = UUID(payload["job_id"])
    with sessions.begin() as session:
        job = session.get(XgjPublishJob, job_id)
        job.result = receipt
        listing = session.get(CycleSellListing, job.listing_id)
        listing.external_listing_id = "43"
        listing.publish_status = "published"
        listing.publish_detail = {**listing.publish_detail, "request": job.request}
        sku_id = listing.sku_id

    row = admin.get(INVENTORY_PATH).json()["items"][0]
    assert row["state"] == "needs_review" and row["review_job_id"] == str(job_id)
    payload = {**payload, "expected_revision": row["listing_revision"]}
    for review in (payload, {**payload, "outcome": "not_created", "product_id": None}):
        response = admin.post(url, json=review)
        assert response.status_code == 409, response.text
        assert "任务回执损坏" in response.json()["detail"]
    retry = {**CREATE, "expected_revision": row["listing_revision"], "mode": "update"}
    response = admin.post(url.removesuffix("/review") + "/publish", json=retry)
    assert response.status_code == 409 and "待核实" in response.json()["detail"]
    provider.assert_not_called()

    with sessions.begin() as session:
        assert queue_sold_out(session, sku_id, payload["shop"]) is None
        job = session.scalars(select(XgjPublishJob)).one()
        assert job.id == job_id and job.result == receipt
        batch = SimpleNamespace(
            items=[{"job_id": str(job_id)}], request_id=job_id, created_at=job.created_at
        )
        item = batch_results(session, [batch])[0]["items"][0]
        assert item["status"] == "needs_review" and not item["awaiting_readback"]
        assert not session.scalar(select(AuditLog).where(AuditLog.action == "xgj.listing_review"))
