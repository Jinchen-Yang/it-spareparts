"""人工研究授权通过真实 API、PostgreSQL 队列和离线 provider 验证。"""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text

from app.agents.adapters import HTTPResearch
from app.agents.jobs import claim_research
from app.agents.manual_requests import ManualExecution, execution_context
from app.agents.worker import run_once
from app.config import Settings
from app.models import AgentJob, AgentRun, ManualResearchRequest, now_utc


def click(client, pn_id, capabilities=("text",), **changes):
    result = client.post(
        f"/api/pn/{pn_id}/refill",
        json={
            "request_id": str(uuid4()),
            "capabilities": list(capabilities),
            **changes,
        },
    )
    assert result.status_code == 202, result.text
    return result.json()["job"]


def test_concurrent_same_request_is_one_job_and_one_audit(login_client, postgres_database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.models import AuditLog

    clients = [login_client(), login_client()]
    pn_id = clients[0].post("/api/pn", json={"pn_display": "DOUBLE-CLICK"}).json()["id"]
    body = {"request_id": str(uuid4()), "capabilities": ["text"]}
    barrier = Barrier(2)

    def submit(index):
        barrier.wait(timeout=10)
        return clients[index].post(f"/api/pn/{pn_id}/refill", json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, [0, 1]))
    assert [item.status_code for item in results] == [202, 202]
    assert len({item.json()["job"]["id"] for item in results}) == 1
    assert sorted(item.json()["created"] for item in results) == [False, True]
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(ManualResearchRequest)) == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "research_request")
            )
            == 1
        )


def test_migration_single_head_zero_drift_and_audit_blocks_downgrade(postgres_database, users):
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from conftest import ALEMBIC_CONFIG

    from app.models import PN, SKU

    config = Config(str(ALEMBIC_CONFIG))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    assert script.get_revision("0020_manual_research").down_revision == "0019_catalog_tasks"
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.check(config)
    # 0022 的 ORM 含 users.can_view_purchase，低于 0022 的 schema 不能再走 ORM 访问 users；
    # 因此先在 head 上用真实入口构造人工请求，再排空可由快照重建的 0021 脏队列
    # （守卫报错要求的“先排空队列”），越过无业务守卫的 0022 回到本用例负责的 0020。
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="DOWNGRADE-GUARD",
            pn_display="DOWNGRADE-GUARD",
            created_by=users["admin"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
        session.flush()
        from app.agents.jobs import enqueue_research

        enqueue_research(session, pn, actor_id=users["admin"].id, request_id=uuid4())
    with postgres_database.engine.begin() as connection:
        connection.execute(text("DELETE FROM nocodb_projection_dirty"))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0020_manual_research")
        connection.commit()
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        with pytest.raises(RuntimeError, match="拒绝破坏性降级"):
            command.downgrade(config, "0019_catalog_tasks")
        connection.rollback()


def test_upgrade_pauses_existing_research_but_keeps_inventory_and_thumbnail(
    postgres_database, users
):
    from alembic import command
    from alembic.config import Config
    from conftest import ALEMBIC_CONFIG

    from app.models import PN, SKU

    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0020_manual_research")
        connection.commit()
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="OLD-MIGRATION",
            pn_display="OLD-MIGRATION",
            created_by=users["admin"].id,
            skus=[SKU(grade="good", qty_on_hand=2), SKU(grade="bad", qty_on_hand=3)],
        )
        session.add(pn)
        session.flush()
        research = AgentJob(
            pn_id=pn.id,
            kind="research",
            status="running",
            attempts=1,
            lease_token=uuid4(),
            # 有效租约必须先停 worker/等待收尾；本例只验证过期旧任务隔离。
            locked_until=now_utc() - timedelta(seconds=1),
        )
        thumbnail = AgentJob(pn_id=pn.id, kind="thumbnail")
        session.add_all([research, thumbnail])
        session.flush()
        run = AgentRun(
            job_id=research.id,
            pn_id=pn.id,
            attempt=1,
            status="waiting_cloud",
            threshold=0.7,
            pn_revision=0,
            result={"kept": "原有结果"},
        )
        session.add(run)
        session.flush()
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0019_catalog_tasks")
        command.upgrade(config, "0020_manual_research")
        connection.commit()
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, research.id)
        assert job.status == "paused" and job.manual_request_id is None
        assert job.lease_token is None and job.locked_until is None
        assert session.get(AgentJob, thumbnail.id).status == "queued"
        saved = session.get(AgentRun, run.id)
        assert saved.status == "expired" and saved.result == {"kept": "原有结果"}
        assert sorted(sku.qty_on_hand for sku in session.get(PN, pn.id).skus) == [2, 3]


def test_creation_never_authorizes_research(login_client, postgres_database):
    client = login_client()
    response = client.post("/api/pn", json={"pn_display": "MANUAL-ONLY"})
    assert response.status_code == 201
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "research")
            )
            == 0
        )
    assert not run_once(postgres_database.sessions, object())


def test_manual_request_replay_and_conflicting_body(login_client, postgres_database):
    client = login_client()
    product = client.post("/api/pn", json={"pn_display": "REQUEST-REPLAY"}).json()
    payload = {
        "request_id": str(uuid4()),
        "capabilities": ["text"],
        "budget_tokens": 24000,
        "max_searches": 2,
    }
    first = client.post(f"/api/pn/{product['id']}/refill", json=payload)
    assert first.status_code == 202, first.text
    assert first.json()["created"] is True
    assert first.json()["job"]["manual_request_id"] == payload["request_id"]
    repeated = client.post(f"/api/pn/{product['id']}/refill", json=payload)
    assert repeated.status_code == 202
    assert repeated.json()["job"]["id"] == first.json()["job"]["id"]
    assert repeated.json()["created"] is False
    conflict = client.post(
        f"/api/pn/{product['id']}/refill", json={**payload, "capabilities": ["images"]}
    )
    assert conflict.status_code == 409
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, UUID(first.json()["job"]["id"]))
        assert job.manual_request_id == UUID(payload["request_id"])


@pytest.mark.parametrize("status", ["queued", "running"])
def test_legacy_queue_and_old_claim_cannot_start_network(login_client, postgres_database, status):
    from app.agents.jobs import ResearchClaim
    from app.agents.worker import process_claim

    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "OLD-QUEUE"}).json()["id"])
    with postgres_database.sessions.begin() as session:
        job = AgentJob(
            kind="research",
            pn_id=pn_id,
            status=status,
            locked_until=now_utc() - timedelta(seconds=1),
        )
        session.add(job)
        session.flush()
        stale = ResearchClaim(job.id, pn_id, uuid4(), uuid4(), 1)
    assert not run_once(postgres_database.sessions, object())
    asyncio.run(process_claim(postgres_database.sessions, stale, object()))
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, job.id).status == "paused"
        assert session.scalar(select(func.count()).select_from(AgentRun)) == 0


@pytest.mark.parametrize("capabilities, expected_brand", [(["text"], "模型品牌"), (["images"], "")])
def test_capabilities_are_separate(login_client, postgres_database, capabilities, expected_brand):
    from test_research_jobs import RecordedResearch

    from app.models import PN

    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-PN-123"}).json()["id"])
    click(client, pn_id, capabilities)

    class Images:
        discoveries = 0

        async def discover_images(self, url):
            self.discoveries += 1
            return []

    images = Images()
    assert run_once(postgres_database.sessions, RecordedResearch(), image_importer=images)
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).brand == expected_brand
    assert images.discoveries == int("images" in capabilities)


def test_revocation_after_search_blocks_next_stage(login_client, postgres_database):
    from test_research_jobs import RecordedResearch

    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "AI-PN-123"}).json()["id"]
    job = click(client, pn_id)

    class Revoke(RecordedResearch):
        analyses = 0

        async def search(self, pn):
            result = await super().search(pn)
            with postgres_database.sessions.begin() as session:
                session.get(
                    ManualResearchRequest, UUID(job["manual_request_id"])
                ).status = "cancelled"
            return result

        async def analyze(self, pn, evidence):
            self.analyses += 1
            return await super().analyze(pn, evidence)

    adapter = Revoke()
    assert run_once(postgres_database.sessions, adapter)
    assert adapter.analyses == 0


def test_budget_is_checked_after_provider_slot_before_http(
    login_client, postgres_database, monkeypatch
):
    from contextlib import asynccontextmanager

    import httpx

    from app.agents import adapters
    from app.config import Settings

    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "BUDGET"}).json()["id"]
    job = click(client, pn_id)
    with postgres_database.sessions.begin() as session:
        # 服务端额度耗尽的旧记录；客户端不能改变请求创建时固化的预算。
        session.get(ManualResearchRequest, UUID(job["manual_request_id"])).settled_tokens = 24000
    calls = []

    @asynccontextmanager
    async def slot(*args):
        yield

    monkeypatch.setattr(adapters, "provider_slot", slot)
    adapter = adapters.HTTPResearch(
        Settings(
            search_model_provider="glm",
            search_model_name="test",
            search_model_api_key="offline-only",
        ),
        transport=httpx.MockTransport(lambda request: calls.append(request)),
    )
    assert run_once(postgres_database.sessions, adapter)
    assert calls == []
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, UUID(job["id"])).attempts == 1
        assert session.get(AgentJob, UUID(job["id"])).status == "failed"
        assert (
            session.get(ManualResearchRequest, UUID(job["manual_request_id"])).external_calls == 0
        )


class Raw(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"usage": {}}'


def test_unknown_usage_keeps_reservation(login_client, postgres_database):
    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "REVIEW-USAGE"}).json()["id"]
    request_id = str(uuid4())
    result = client.post(
        f"/api/pn/{pn_id}/refill",
        json={
            "request_id": request_id,
            "capabilities": ["text"],
        },
    )
    assert result.status_code == 202
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    adapter = HTTPResearch(
        Settings(
            text_model_provider="glm",
            text_model_name="offline",
            text_model_api_key="synthetic-only",
        ),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Raw())),
    )

    async def run():
        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            await adapter._request("text", {"messages": [], "max_tokens": 10})

    asyncio.run(run())
    with postgres_database.sessions() as session:
        row = session.get(ManualResearchRequest, UUID(request_id))
        assert row.reserved_tokens > 0, (
            row.reserved_tokens,
            row.settled_tokens,
            row.external_calls,
        )


def test_images_only_preserves_existing_text_status(login_client, postgres_database):
    from uuid import uuid4

    from test_research_jobs import RecordedResearch

    from app.agents.worker import run_once
    from app.models import PN

    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-PN-123"}).json()["id"])
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        pn.fill_status = "ai_filled"
        pn.confidence = 0.95
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={
            "request_id": str(uuid4()),
            "capabilities": ["images"],
        },
    )
    assert response.status_code == 202

    class Images:
        async def discover_images(self, url):
            return []

    assert run_once(postgres_database.sessions, RecordedResearch(), image_importer=Images())
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert (pn.fill_status, pn.confidence) == ("ai_filled", 0.95)


def test_revoke_while_waiting_provider_slot_blocks_http(
    login_client, postgres_database, monkeypatch
):
    from contextlib import asynccontextmanager
    from uuid import uuid4

    from app.agents import adapters

    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "REVIEW-PROVIDER-QUEUE"}).json()["id"]
    request_id = uuid4()
    result = client.post(
        f"/api/pn/{pn_id}/refill", json={"request_id": str(request_id), "capabilities": ["text"]}
    )
    assert result.status_code == 202
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    calls = []

    @asynccontextmanager
    async def slot(*args):
        with postgres_database.sessions.begin() as session:
            session.get(ManualResearchRequest, request_id).status = "cancelled"
        yield

    monkeypatch.setattr(adapters, "provider_slot", slot)
    adapter = HTTPResearch(
        Settings(
            text_model_provider="glm",
            text_model_name="offline",
            text_model_api_key="synthetic-only",
        ),
        transport=httpx.MockTransport(lambda request: calls.append(request)),
    )

    async def run():
        from app.agents.contracts import ResearchError

        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            try:
                await adapter._request("text", {"messages": []})
            except ResearchError:
                pass
            else:
                raise AssertionError("must refuse revoked request")

    asyncio.run(run())
    assert calls == []


def test_revoke_while_waiting_cloud_executor_blocks_operation(login_client, postgres_database):
    from threading import Event
    from uuid import uuid4

    from app.agents.contracts import ResearchError
    from app.agents.images import CloudResearchImages

    client = login_client()
    pn_id = client.post("/api/pn", json={"pn_display": "REVIEW-CLOUD-QUEUE"}).json()["id"]
    request_id = uuid4()
    result = client.post(
        f"/api/pn/{pn_id}/refill", json={"request_id": str(request_id), "capabilities": ["images"]}
    )
    assert result.status_code == 202
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)

    class Cloud:
        calls = 0

        def discover_remote_images(self, source):
            self.calls += 1
            return []

    cloud = Cloud()
    importer = CloudResearchImages(postgres_database.sessions, cloud, object(), object())
    blocked = Event()
    importer._cloud_executor.submit(blocked.wait, 10)

    async def run():
        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            pending = asyncio.create_task(importer.discover_images("https://example.com/product"))
            await asyncio.sleep(0.05)
            with postgres_database.sessions.begin() as session:
                session.get(ManualResearchRequest, request_id).status = "cancelled"
            blocked.set()
            try:
                await pending
            except ResearchError:
                pass
            else:
                raise AssertionError("must refuse revoked request")

    try:
        asyncio.run(run())
    finally:
        blocked.set()
        importer.close()
    assert cloud.calls == 0


def test_checkpoint_retry_preserves_original_catalog_baseline(login_client, postgres_database):
    from datetime import timedelta
    from uuid import uuid4

    from catalog_test_helpers import edit_pn
    from test_research_jobs import RecordedResearch

    from app.agents.contracts import ResearchError
    from app.agents.worker import run_once
    from app.models import PN, AgentJob, now_utc

    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-PN-123"}).json()["id"])
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={
            "request_id": str(uuid4()),
            "capabilities": ["text", "images"],
        },
    )
    assert response.status_code == 202
    job_id = UUID(response.json()["job"]["id"])

    class Changed(RecordedResearch):
        async def analyze(self, pn, evidence):
            assert (
                edit_pn(
                    client, f"/api/pn/{pn_id}", json={"summary": "人工更新后的关键参数"}
                ).status_code
                == 200
            )
            return await super().analyze(pn, evidence)

    class FailedImages:
        async def discover_images(self, url):
            raise ResearchError("synthetic remote unavailable")

    class RecoveredImages:
        async def discover_images(self, url):
            return []

    assert run_once(postgres_database.sessions, Changed(), image_importer=FailedImages())
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == ""
        job = session.get(AgentJob, job_id)
        assert job.status == "queued"
        job.available_at = now_utc() - timedelta(seconds=1)
    assert run_once(
        postgres_database.sessions, RecordedResearch(), image_importer=RecoveredImages()
    )
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == ""
