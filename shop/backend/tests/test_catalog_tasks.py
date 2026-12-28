"""真实PG：缺项独立、人工CAS/审计、并发认领、公平排队和显式失败重试。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID

import pytest
from pydantic import ValidationError
from research_test_helpers import enqueue_manual, request_body, request_research
from sqlalchemy import func, select

from app.agents.jobs import apply_fields, claim_research, fail_research
from app.config import Settings
from app.models import PN, SKU, AgentJob, AgentRun, now_utc
from app.services.catalog import refresh_catalog
from app.services.itsp_catalog import sync_due_catalog

pytestmark = pytest.mark.postgres


def create(client, name="TASK-1", **fields):
    response = client.post("/api/pn", json={"pn_display": name, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def patch(client, pn, **fields):
    return client.patch(
        f"/api/pn/{pn['id']}", json={"expected_catalog_revision": pn["catalog_revision"], **fields}
    )


def test_missing_fields_survive_single_manual_confirmation_and_have_no_image_dependency(
    login_client,
):
    client = login_client("staff")
    pn = create(
        client,
        brand="测试",
        category_major="处理器",
        summary="商品规格",
        specs={"cpu_cores": 24, "socket": "LGA3647"},
    )
    changed = patch(client, pn, summary="人工简介").json()
    assert changed["fill_status"] == "confirmed"
    assert not changed["catalog_completeness"]["complete"]
    rows = client.get("/api/catalog-tasks", params={"scope": "all"}).json()["items"]
    assert rows[0]["pn_id"] == pn["id"]
    assert {x["field"] for x in rows[0]["completeness"]["missing_fields"]} == {
        "good_title",
        "bad_title",
        "good_description",
        "bad_description",
    }
    changed = patch(
        client,
        changed,
        skus=[
            {"grade": grade, "title": "已核对标题", "description": "已核对资料"}
            for grade in ("good", "bad")
        ],
    ).json()
    assert changed["catalog_completeness"]["complete"]
    assert not changed["has_image"]
    assert client.get("/api/catalog-tasks", params={"scope": "all"}).json()["total"] == 0
    assert (
        client.get("/api/catalog-tasks", params={"status": "complete", "scope": "all"}).json()[
            "total"
        ]
        == 1
    )


@pytest.mark.parametrize(
    "category,specs,missing",
    [
        ("CPU", {"核心数": "24核", "cpu_socket": "LGA3647"}, set()),
        (
            "内存",
            {
                "memory_capacity": {"value": 32, "unit": "GB"},
                "generation": "DDR4",
                "frequency": "3200 MT/s",
            },
            set(),
        ),
        ("服务器内存", {"容量": "32GB", "内存代际": "DDR4", "频率": 3200}, {"specs.频率"}),
        ("硬盘", {"容量": "1.2TB", "interface": "SAS", "form_factor": "2.5英寸"}, set()),
        ("硬盘", {"容量": "0.8TB", "interface": "SAS", "form_factor": "2.5英寸"}, set()),
        ("SSD", {"容量": "960GB", "接口": "SATA", "尺寸": "未知"}, {"specs.尺寸"}),
        ("其他备件", {}, set()),
    ],
)
def test_conservative_category_rules_do_not_invent_units(login_client, category, specs, missing):
    pn = create(login_client(), category_major=category, specs=specs)
    assert {
        x["field"]
        for x in pn["catalog_completeness"]["missing_fields"]
        if x["field"].startswith("specs.")
    } == missing
    assert pn["specs"] == specs


def test_manual_clear_is_still_a_visible_protected_missing_field(login_client, postgres_database):
    client = login_client()
    pn = create(client, brand="原品牌")
    changed = patch(client, pn, brand="").json()
    item = next(
        x for x in changed["catalog_completeness"]["missing_fields"] if x["field"] == "brand"
    )
    assert item["reason"] == "manual_empty"
    with postgres_database.sessions.begin() as session:
        model = session.get(PN, UUID(pn["id"]))
        model.itsp_snapshot = {"status": "exact", "fields": {"brand": "上游品牌"}}
        refresh_catalog(session, model)
    assert client.get(f"/api/pn/{pn['id']}").json()["brand"] == ""


def test_manual_cleared_parameter_alias_is_reported_as_intentional(login_client):
    client = login_client()
    pn = create(client, category_major="CPU", specs={"cpu_cores": 24, "socket": "LGA3647"})
    changed = patch(client, pn, specs_patch={"cpu_cores": None}).json()
    assert (
        next(
            item
            for item in changed["catalog_completeness"]["missing_fields"]
            if item["field"] == "specs.核数"
        )["reason"]
        == "manual_empty"
    )


def test_initial_manual_values_have_actor_and_per_field_audit(login_client, users):
    client = login_client("staff")
    pn = create(client, brand="人工品牌", specs={"核数": 24})
    history = client.get(f"/api/pn/{pn['id']}/catalog-audit").json()["items"]
    assert {(item["field"], item["after"]) for item in history} == {
        ("brand", "人工品牌"),
        ("specs.核数", 24),
    }
    assert all(item["actor"]["id"] == str(users["staff"].id) for item in history)


def test_long_existing_parameter_name_remains_editable_and_auditable(login_client):
    client = login_client()
    name = "完整原参数名" * 80
    pn = create(client, specs={name: "原值"})
    result = patch(client, pn, specs_patch={name: "新值"})
    assert result.status_code == 200, result.text
    history = client.get(f"/api/pn/{pn['id']}/catalog-audit").json()["items"]
    assert any(
        item["field"] == "specs." + name and item["before"] == "原值" and item["after"] == "新值"
        for item in history
    )


def test_human_cas_rejects_missing_version_and_concurrent_stale_edit_with_exact_audit(
    login_client, postgres_database, users
):
    clients = [login_client(), login_client("staff")]
    pn = create(clients[0])
    barrier = Barrier(2)
    assert clients[0].patch(f"/api/pn/{pn['id']}", json={"brand": "旧页面"}).status_code == 409

    def edit(index):
        barrier.wait(timeout=10)
        return patch(clients[index], pn, brand=f"员工{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, range(2)))
    assert sorted(x.status_code for x in results) == [200, 409]
    winner = next(x.json() for x in results if x.status_code == 200)
    history = clients[0].get(f"/api/pn/{pn['id']}/catalog-audit").json()
    assert history["total"] == 1
    item = history["items"][0]
    assert (item["field"], item["before"], item["after"]) == ("brand", "", winner["brand"])
    assert item["actor"]["id"] == str(users["admin" if winner["brand"] == "员工0" else "staff"].id)
    assert item["catalog_revision"] == winner["catalog_revision"]


def test_upstream_refresh_advances_catalog_cas_and_parameter_audit_is_per_key(
    login_client, postgres_database
):
    client = login_client()
    pn = create(client)
    with postgres_database.sessions.begin() as session:
        model = session.get(PN, UUID(pn["id"]))
        model.itsp_snapshot = {
            "status": "exact",
            "fields": {"brand": "上游", "specs": {"容量": "32GB"}},
        }
        refresh_catalog(session, model)
    assert patch(client, pn, summary="旧表单").status_code == 409
    current = client.get(f"/api/pn/{pn['id']}").json()
    response = patch(client, current, specs_patch={"容量": None, "接口": "SAS"})
    assert response.status_code == 200, response.text
    history = client.get(f"/api/pn/{pn['id']}/catalog-audit").json()["items"]
    assert {(x["field"], x["before"], x["after"]) for x in history} == {
        ("specs.容量", "32GB", None),
        ("specs.接口", None, "SAS"),
    }


def test_shared_claim_is_atomic_and_filters_do_not_hide_claimed_tasks(login_client, users):
    clients = [login_client(), login_client("staff")]
    pn = create(clients[0])
    barrier = Barrier(2)

    def claim(index):
        barrier.wait(timeout=10)
        return clients[index].post(
            f"/api/pn/{pn['id']}/catalog-assignment",
            json={
                "expected_revision": 0,
                "assignee_id": str(users["admin" if index == 0 else "staff"].id),
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, range(2)))
    assert sorted(x.status_code for x in results) == [200, 409]
    # 零库存 PN 已被认领：默认人口凭「已指派」保留，无需切换全部。
    assert clients[0].get("/api/catalog-tasks").json()["total"] == 1
    assert clients[0].get("/api/catalog-tasks?assignee=unassigned").json()["total"] == 0
    people = clients[1].get("/api/catalog-tasks/assignees").json()["items"]
    assert all(set(item) == {"id", "display_name"} for item in people)


def test_queue_four_new_to_one_history_and_failure_loses_new_priority(
    login_client, postgres_database
):
    client = login_client()
    old = create(client, "OLD")
    with postgres_database.sessions.begin() as session:
        enqueue_manual(session, session.get(PN, UUID(old["id"])))
    with postgres_database.sessions.begin() as session:
        job = session.scalar(select(AgentJob).where(AgentJob.pn_id == UUID(old["id"])))
        job.priority = 0
        job.created_at = now_utc() - timedelta(days=2)
        job.available_at = job.created_at
    fresh = [create(client, f"NEW-{i}")["id"] for i in range(5)]
    with postgres_database.sessions.begin() as session:
        for pn_id in fresh:
            enqueue_manual(session, session.get(PN, UUID(pn_id)))
    claims = []
    for _ in range(6):
        with postgres_database.sessions.begin() as session:
            claim = claim_research(session, 0.7)
            claims.append(claim)
            apply_fields(session, claim, {"fields": []})
    assert {str(x.pn_id) for x in claims[:4]} <= set(fresh)
    assert str(claims[4].pn_id) == old["id"]
    with postgres_database.sessions.begin() as session:
        product = session.get(PN, claims[0].pn_id)
        enqueue_manual(session, product)
        claim = claim_research(session, 0.7, pn_ids=[product.id])
        fail_research(session, claim, "可重试错误")
        assert session.get(AgentJob, claim.id).priority == 0


def test_failed_retry_is_explicit_idempotent_and_keeps_original_attempts(
    login_client, postgres_database
):
    client = login_client()
    pn = create(client)
    request_research(client, pn["id"])
    with postgres_database.sessions.begin() as session:
        old = session.scalar(select(AgentJob).where(AgentJob.pn_id == UUID(pn["id"])))
        old.status = "failed"
        old.attempts = 3
        old_id = str(old.id)
    payload = request_body(job_id=old_id)
    response = client.post(f"/api/pn/{pn['id']}/retry-research", json=payload)
    assert response.status_code == 202, response.text
    repeated = client.post(f"/api/pn/{pn['id']}/retry-research", json=payload)
    assert repeated.json()["job"]["id"] == response.json()["job"]["id"]
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, UUID(old_id)).attempts == 3
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 2


def test_upstream_ambiguity_is_visible_as_a_conflict(login_client, postgres_database):
    client = login_client()
    pn = create(client)
    with postgres_database.sessions.begin() as session:
        model = session.get(PN, UUID(pn["id"]))
        model.itsp_snapshot = {"status": "exact", "needs_review": True, "fields": {}}
        refresh_catalog(session, model)
    rows = client.get("/api/catalog-tasks?reason=conflict").json()["items"]
    assert rows[0]["completeness"]["conflicts"][0]["reason"] == "upstream_review"


def test_tasks_default_population_stock_review_or_assigned_and_all_scope(
    login_client, postgres_database, users
):
    """默认人口排除导入的零库存 PN；有库存、上游待核对、已指派任一命中即保留。"""
    client = login_client()
    stocked = create(client, "POP-STOCK")
    review = create(client, "POP-REVIEW")
    claimed = create(client, "POP-CLAIM")
    zero = create(client, "POP-ZERO")
    with postgres_database.sessions.begin() as session:
        good = select(SKU).where(SKU.pn_id == UUID(stocked["id"]), SKU.grade == "good")
        session.scalars(good).one().qty_on_hand = 1
        model = session.get(PN, UUID(review["id"]))
        model.itsp_snapshot = {"status": "exact", "needs_review": True, "fields": {}}
        refresh_catalog(session, model)
    claim = client.post(
        f"/api/pn/{claimed['id']}/catalog-assignment",
        json={"expected_revision": 0, "assignee_id": str(users["staff"].id)},
    )
    assert claim.status_code == 200, claim.text
    default = client.get("/api/catalog-tasks").json()
    assert default["total"] == 3
    assert {item["pn_id"] for item in default["items"]} == {
        stocked["id"],
        review["id"],
        claimed["id"],
    }
    everything = client.get("/api/catalog-tasks", params={"scope": "all"}).json()
    assert everything["total"] == 4
    assert {item["pn_id"] for item in everything["items"]} == {
        stocked["id"],
        review["id"],
        claimed["id"],
        zero["id"],
    }
    # 计数与分页同条件：超末页返回同一范围总数；非法范围值 422。
    assert client.get("/api/catalog-tasks", params={"page": 50}).json()["total"] == 3
    assert client.get("/api/catalog-tasks", params={"scope": "bogus"}).status_code == 422
    # 与负责人筛选组合：默认人口内只剩已指派的 claimed。
    mine = client.get("/api/catalog-tasks", params={"assignee": str(users["staff"].id)}).json()
    assert {item["pn_id"] for item in mine["items"]} == {claimed["id"]}
    # 坏件库存同样计入好坏合计：zero 补一件坏件后进入默认人口。
    with postgres_database.sessions.begin() as session:
        bad = select(SKU).where(SKU.pn_id == UUID(zero["id"]), SKU.grade == "bad")
        session.scalars(bad).one().qty_on_hand = 1
    assert client.get("/api/catalog-tasks").json()["total"] == 4


def test_threshold_below_seventy_percent_is_configuration_error():
    with pytest.raises(ValidationError):
        Settings(ai_confidence_threshold=0.69)
    assert Settings(ai_confidence_threshold=0.7).ai_confidence_threshold == 0.7


def test_internal_claim_and_commit_cannot_bypass_strict_minimum_confidence(
    login_client, postgres_database
):
    client = login_client()
    pn = create(client)
    request_research(client, pn["id"])
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.1)
        run = session.get(AgentRun, claim.run_id)
        assert run.threshold == 0.7
        # 历史低阈值记录及错误的 eligible 标志都不能绕过提交侧下限。
        run.threshold = 0.1
        assert apply_fields(
            session,
            claim,
            {
                "fields": [
                    {"field": "brand", "value": "低分结果", "confidence": 0.7, "eligible": True}
                ]
            },
        )
        assert session.get(PN, UUID(pn["id"])).brand == ""
        assert run.result["applied_fields"] == []
        assert run.result["skipped_fields"] == ["brand"]


def test_independent_upstream_sync_does_not_observe_ai_pause(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "app.services.itsp_catalog.sync_catalog",
        lambda sessions, settings: seen.append(settings.ai_paused) or {"checked": 1},
    )
    assert sync_due_catalog(object(), Settings(ai_paused=True))
    assert seen == [True]
