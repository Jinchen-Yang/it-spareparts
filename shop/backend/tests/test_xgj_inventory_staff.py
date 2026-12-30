"""员工可实名提交挂牌，批次只归本人，异常任务仍由管理员核对。"""

from uuid import UUID, uuid4

import pytest
from test_xgj_inventory import CREATE, INVENTORY_PATH, _complete_job, _seed_inventory

from app.config import Settings
from app.models import now_utc
from app.xgj_batch_models import XgjListingBatch
from app.xianguanjia_models import XgjPublishJob

BATCHES = f"{INVENTORY_PATH}/batches"


@pytest.fixture
def sku_id(postgres_settings, postgres_database, users, monkeypatch):
    monkeypatch.setattr(Settings, "xgj_open_api_ready", property(lambda self: True))
    monkeypatch.setattr(postgres_settings, "xgj_open_api_shop", "test-shop")
    return _seed_inventory(postgres_database, users)


@pytest.mark.parametrize("action", ["description", "delist"])
def test_staff_can_publish_and_manage_listing(
    sku_id, login_client, postgres_database, users, action
):
    staff = login_client("staff")
    url = f"{INVENTORY_PATH}/{sku_id}"
    created = staff.post(f"{url}/publish", json=CREATE)
    _complete_job(postgres_database, created)
    (row,) = staff.get(INVENTORY_PATH).json()["items"]
    payload = {"expected_revision": row["listing_revision"]}
    if action == "description":
        payload["description"] = "修改后的商品简介"
    changed = staff.post(f"{url}/{action}", json=payload)
    assert changed.status_code == 202, changed.text
    with postgres_database.sessions() as session:
        for response in (created, changed):
            job = session.get(XgjPublishJob, UUID(response.json()["job_id"]))
            assert job.confirmed_by == users["staff"].id


def test_staff_batch_is_private_even_with_same_request_id(
    sku_id, login_client, postgres_database, users
):
    staff, admin = login_client("staff"), login_client()
    request_id = uuid4()
    detail = f"{BATCHES}/{request_id}"
    batch = {
        "request_id": str(request_id),
        "items": [{"sku_id": str(sku_id), "action": "publish", "payload": CREATE}],
    }
    invalid = staff.post(BATCHES, json=batch, headers={"X-CSRF-Token": "invalid"})
    assert invalid.status_code == 403
    accepted = staff.post(BATCHES, json=batch)
    assert accepted.status_code == 202, accepted.text
    receipt = accepted.json()
    (item,) = receipt["items"]
    assert item["status"] == "queued"
    with postgres_database.sessions() as session:
        owner = users["staff"].id
        key = {"created_by": owner, "request_id": request_id}
        assert session.get(XgjListingBatch, key).items[0]["job_id"] == item["job_id"]
        assert session.get(XgjPublishJob, UUID(item["job_id"])).confirmed_by == owner
    assert admin.get(BATCHES).json() == {"items": []}
    assert admin.get(detail).status_code == 404

    # 同号同请求由另一人提交，只返回其本人的结果；已有待执行任务禁止重复入队。
    other = admin.post(BATCHES, json=batch)
    assert other.status_code == 202, other.text
    (rejected,) = other.json()["items"]
    assert rejected["status"] == "rejected" and rejected["job_id"] is None
    assert admin.get(detail).json() == other.json()
    assert admin.get(BATCHES).json() == {"items": [other.json()]}
    assert staff.get(detail).json() == receipt
    assert staff.get(BATCHES).json() == {"items": [receipt]}
    assert staff.post(BATCHES, json=batch).json() == receipt


def test_staff_cannot_review_own_uncertain_listing(sku_id, login_client, postgres_database):
    staff = login_client("staff")
    url = f"{INVENTORY_PATH}/{sku_id}"
    created = staff.post(f"{url}/publish", json=CREATE)
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    with postgres_database.sessions.begin() as session:
        job = session.get(XgjPublishJob, UUID(job_id))
        job.status = "failed"
        job.finished_at = now_utc()
        job.result = {"phase": "creating", "needs_review": True}
    (row,) = staff.get(INVENTORY_PATH).json()["items"]
    assert row["state"] == "needs_review"
    payload = {
        "shop": "test-shop",
        "job_id": job_id,
        "expected_revision": row["listing_revision"],
        "reason": "按原店商家编码核对",
    }
    for decision in ({"outcome": "verify", "product_id": "43"}, {"outcome": "not_created"}):
        assert staff.post(f"{url}/review", json={**payload, **decision}).status_code == 403
    retry = {**CREATE, "expected_revision": row["listing_revision"]}
    assert staff.post(f"{url}/publish", json=retry).status_code == 409
