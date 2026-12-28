"""撤权必须释放人工请求、PN 和租约；离线适配器不访问外部服务。"""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.agents.jobs import claim_research
from app.agents.worker import process_claim
from app.models import AgentJob, AgentRun, ManualResearchRequest, User, now_utc


def submit(client, pn_id, capabilities=("text",)):
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={"request_id": str(uuid4()), "capabilities": list(capabilities)},
    )
    assert response.status_code == 202, response.text
    return response.json()["job"]


def test_claim_finalizes_queued_request_of_inactive_actor(login_client, postgres_database, users):
    staff, admin = login_client("staff"), login_client()
    pn_id = staff.post("/api/pn", json={"pn_display": "INACTIVE-QUEUED"}).json()["id"]
    job = submit(staff, pn_id)
    # 模拟既有停用记录，验证领取路径自身仍有撤权收尾能力。
    with postgres_database.sessions.begin() as session:
        session.get(User, users["staff"].id).active = False
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7) is None
    with postgres_database.sessions() as session:
        saved = session.get(AgentJob, UUID(job["id"]))
        assert saved.status == "cancelled"
        assert saved.lease_token is None and saved.locked_until is None
        assert (
            session.get(ManualResearchRequest, UUID(job["manual_request_id"])).status == "cancelled"
        )
    assert admin.get(f"/api/pn/{pn_id}/runs").json()["active_jobs"] == []
    submit(admin, pn_id)


@pytest.mark.parametrize("state", ["queued", "running", "waiting_cloud"])
@pytest.mark.parametrize("next_action", ["click", "merge"])
def test_deactivation_transaction_releases_pn(
    login_client, postgres_database, users, state, next_action
):
    from app.agents.jobs import defer_research
    from app.services.cloud_service import CloudPaused

    staff, admin = login_client("staff"), login_client()
    pn_id = staff.post("/api/pn", json={"pn_display": "DISABLE-ACTOR"}).json()["id"]
    job = submit(staff, pn_id)
    claim = None
    if state != "queued":
        with postgres_database.sessions.begin() as session:
            claim = claim_research(session, 0.7)
            if state == "waiting_cloud":
                assert defer_research(session, claim, CloudPaused("debt"))
    response = admin.patch(f"/api/users/{users['staff'].id}", json={"active": False})
    assert response.status_code == 200, response.text
    with postgres_database.sessions() as session:
        saved = session.get(AgentJob, UUID(job["id"]))
        assert saved.status == "cancelled" and saved.finished_at is not None
        assert saved.lease_token is None and saved.locked_until is None
        assert (
            session.get(ManualResearchRequest, UUID(job["manual_request_id"])).status == "cancelled"
        )
        if claim:
            assert session.get(AgentRun, claim.run_id).status == "expired"
    assert admin.get(f"/api/pn/{pn_id}/runs").json()["active_jobs"] == []
    assert staff.get(f"/api/pn/{pn_id}/runs").status_code == 401
    if next_action == "click":
        submit(admin, pn_id)
    else:
        target = admin.post("/api/pn", json={"pn_display": "MERGE-AFTER-DISABLE"}).json()["id"]
        pair = {"source_pn_id": pn_id, "target_pn_id": target}
        preview = admin.post("/api/alias-merges/preview", json=pair)
        assert preview.status_code == 200, preview.text
        result = admin.post(
            "/api/alias-merges",
            json={
                **pair,
                "version_token": preview.json()["version_token"],
                "idempotency_key": str(uuid4()),
            },
        )
        assert result.status_code == 202, result.text
    if claim:
        # 已取消后到达的旧 worker 不能恢复请求、写资料或重新排队。
        asyncio.run(process_claim(postgres_database.sessions, claim, object()))
        with postgres_database.sessions() as session:
            assert session.get(AgentJob, claim.id).status == "cancelled"


def test_revocation_exception_finalizes_without_valid_lease(login_client, postgres_database, users):
    from test_research_jobs import RecordedResearch

    from app.agents.manual_requests import check_outbound

    client = login_client("staff")
    pn_id = client.post("/api/pn", json={"pn_display": "REVOKE-IN-PROVIDER"}).json()["id"]
    job = submit(client, pn_id)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)

    class RevokeInFlight(RecordedResearch):
        async def search(self, pn):
            with postgres_database.sessions.begin() as session:
                session.get(User, users["staff"].id).active = False
                row = session.get(AgentJob, claim.id)
                row.lease_token = uuid4()
                row.locked_until = now_utc() - timedelta(seconds=1)
                session.get(AgentRun, claim.run_id).result = {"kept": "已保存的文字"}
            check_outbound()
            raise AssertionError("撤权后不得继续")

    asyncio.run(process_claim(postgres_database.sessions, claim, RevokeInFlight()))
    with postgres_database.sessions() as session:
        saved = session.get(AgentJob, claim.id)
        assert saved.status == "cancelled" and saved.lease_token is None
        assert (
            session.get(ManualResearchRequest, UUID(job["manual_request_id"])).status == "cancelled"
        )
        assert session.get(AgentRun, claim.run_id).result == {"kept": "已保存的文字"}
        assert session.get(AgentRun, claim.run_id).status == "expired"


def test_emergency_pause_stops_claims_and_inflight_outbound(login_client, postgres_database):
    from test_research_jobs import RecordedResearch

    from app.agents.manual_requests import check_outbound
    from app.catalog_task_models import CatalogQueueState

    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "EMERGENCY-STOP"}).json()["id"]
    submit(client, pn_id)
    with postgres_database.sessions.begin() as session:
        session.get(CatalogQueueState, 1).research_paused = True
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7) is None
        session.get(CatalogQueueState, 1).research_paused = False
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)

    class PauseInFlight(RecordedResearch):
        async def search(self, pn):
            with postgres_database.sessions.begin() as session:
                session.get(CatalogQueueState, 1).research_paused = True
            check_outbound()
            raise AssertionError("暂停后不得继续联网")

    asyncio.run(process_claim(postgres_database.sessions, claim, PauseInFlight()))
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, claim.id)
        assert job.status == "cancelled" and job.lease_token is None
        assert session.get(ManualResearchRequest, claim.manual_request_id).status == "cancelled"
        assert session.get(AgentRun, claim.run_id).status == "expired"


def test_text_and_images_can_run_concurrently_with_separate_idempotency(
    login_client, postgres_database
):
    from concurrent.futures import ThreadPoolExecutor

    clients = [login_client(), login_client()]
    pn_id = clients[0].post("/api/pn", json={"pn_display": "TWO-CAPABILITIES"}).json()["id"]
    bodies = [{"request_id": str(uuid4()), "capabilities": [cap]} for cap in ["text", "images"]]

    def post(index):
        return clients[index].post(f"/api/pn/{pn_id}/refill", json=bodies[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, [0, 1]))
    assert [item.status_code for item in responses] == [202, 202]
    assert len({item.json()["job"]["id"] for item in responses}) == 2
    for index in [0, 1]:
        replay = post(index)
        assert replay.status_code == 202 and not replay.json()["created"]
        assert replay.json()["job"]["id"] == responses[index].json()["job"]["id"]
    history = clients[0].get(f"/api/pn/{pn_id}/runs").json()
    assert {tuple(job["capabilities"]) for job in history["active_jobs"]} == {
        ("text",),
        ("images",),
    }
    with postgres_database.sessions.begin() as session:
        first, second = claim_research(session, 0.7), claim_research(session, 0.7)
        assert first.id != second.id
    for body in bodies:
        conflict = clients[0].post(
            f"/api/pn/{pn_id}/refill", json={**body, "request_id": str(uuid4())}
        )
        assert conflict.status_code == 409
    other = clients[0].post("/api/pn", json={"pn_display": "OTHER-PN"}).json()["id"]
    assert (
        clients[0]
        .post(
            f"/api/pn/{other}/refill",
            json={
                "request_id": str(uuid4()),
                "capabilities": ["text"],
            },
        )
        .status_code
        == 409
    )
    staff = login_client("staff")
    assert (
        staff.post(
            f"/api/pn/{pn_id}/refill",
            json={
                "request_id": str(uuid4()),
                "capabilities": ["images"],
            },
        ).status_code
        == 409
    )


@pytest.mark.parametrize("budget", [-1, 0, 1, 100000])
def test_api_ignores_client_selected_token_budget(
    login_client, postgres_database, test_app, budget
):
    client = login_client("staff")
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 12000}
    )
    pn_id = client.post("/api/pn", json={"pn_display": "FIXED-BUDGET"}).json()["id"]
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={
            "request_id": str(uuid4()),
            "capabilities": ["text"],
            "budget_tokens": budget,
        },
    )
    assert response.status_code == 202, response.text
    with postgres_database.sessions() as session:
        assert session.scalar(select(ManualResearchRequest)).budget_tokens == 12000


def test_cloud_parking_does_not_requeue_source_less_research(login_client, postgres_database):
    from app.services.cloud_service import CloudGate, park_expired_jobs

    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "LEGACY-CLOUD"}).json()["id"])
    with postgres_database.sessions.begin() as session:
        legacy = AgentJob(
            kind="research",
            pn_id=pn_id,
            status="running",
            locked_until=now_utc() - timedelta(seconds=1),
        )
        thumbnail = AgentJob(
            kind="thumbnail",
            pn_id=pn_id,
            status="running",
            attempts=1,
            locked_until=now_utc() - timedelta(seconds=1),
        )
        session.add_all([legacy, thumbnail])
    CloudGate(postgres_database.sessions).pause("debt")
    assert park_expired_jobs(postgres_database.sessions) == 1
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, legacy.id).status == "running"
        assert session.get(AgentJob, thumbnail.id).status == "queued"
