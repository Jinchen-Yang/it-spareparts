"""真实 PostgreSQL 验证欠费隔离、单探测、原尝试续跑和人工保护。"""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta

import httpx
import pytest
from research_test_helpers import enqueue_manual
from sqlalchemy import func, select

from app.agents.contracts import (
    AnalysisResult,
    Evidence,
    FieldProposal,
    ImageProposal,
    SearchResult,
)
from app.agents.jobs import (
    claim_research,
    defer_research,
    fail_research,
    record_manual_fields,
)
from app.agents.worker import run_once
from app.cloud_service_models import CloudServiceState
from app.config import Settings
from app.models import PN, SKU, AgentJob, AgentRun, Image, now_utc
from app.services.cloud_images import HTTPCloudImages
from app.services.cloud_service import CloudGate, CloudPaused, park_expired_jobs, public_status
from app.services.queue import claim_job, defer_job, enqueue_thumbnail
from app.services.storage import StorageUnavailable

SOURCE = "https://example.com/product/SAFE-PN-1"


def response(status, data):
    return httpx.Response(status, stream=httpx.ByteStream(json.dumps(data).encode()))


def cloud(database, handler):
    settings = Settings(
        cloud_images_url="https://cloud.invalid",
        cloud_images_secret="only-tests-secret-at-least-thirty-two",
    )
    return HTTPCloudImages(
        settings, sessions=database.sessions, transport=httpx.MockTransport(handler)
    )


def new_pn(database, users):
    with database.sessions.begin() as session:
        pn = PN(
            pn_norm="SAFE-PN-1",
            pn_display="SAFE-PN-1",
            created_by=users["admin"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
        session.flush()
        enqueue_manual(session, pn)
        return pn.id


def resume(gate):
    with gate.sessions.begin() as session:
        session.get(CloudServiceState, "images").next_probe_at = now_utc() - timedelta(seconds=1)
    token = gate.claim_probe()
    assert token is not None
    assert gate.finish_probe(token, healthy=True)


@pytest.mark.parametrize(
    "payload,reason",
    [
        ({"ErrorCode": "AccessDenied", "ErrorMessage": "Current user is in debt"}, "debt"),
        ({"Code": "AccessDenied", "Message": "Current user is in debt."}, "debt"),
        ({"ErrorCode": "AccessDenied", "ErrorMessage": "Permission denied"}, "authentication"),
        ({"ErrorCode": "OtherError", "ErrorMessage": "Current user is in debt"}, "authentication"),
    ],
)
def test_only_confirmed_debt_is_classified_and_persisted(postgres_database, payload, reason):
    calls = []

    def handler(request):
        calls.append(request)
        return response(403, payload)

    client = cloud(postgres_database, handler)
    with pytest.raises(CloudPaused) as error:
        client.inspect("uploads/a/b", "image/png")
    assert error.value.reason_code == reason
    # 新客户端/新会话仍读持久闸门，不会再次访问已停用供应商。
    with pytest.raises(CloudPaused):
        cloud(postgres_database, handler).inspect("uploads/a/b", "image/png")
    assert len(calls) == 1
    with postgres_database.sessions() as session:
        state = public_status(session)
        assert state["state"] == "paused" and state["reason_code"] == reason
        assert "AccessDenied" not in json.dumps(state, default=str)


def test_external_page_503_is_not_global_service_outage(postgres_database):
    client = cloud(postgres_database, lambda _: response(503, {"error": "storage_unavailable"}))
    with pytest.raises(StorageUnavailable) as error:
        client.discover_remote_images(SOURCE)
    assert not isinstance(error.value, CloudPaused)
    with postgres_database.sessions() as session:
        assert public_status(session)["state"] == "ready"


def test_network_outage_and_exact_not_found_probe_recover_without_write(postgres_database):
    def offline(request):
        raise httpx.ConnectError("secret internal endpoint", request=request)

    client = cloud(postgres_database, offline)
    with pytest.raises(CloudPaused, match="暂时不可用"):
        client.inspect("uploads/a/b", "image/png")
    gate = client.gate
    with gate.sessions.begin() as session:
        session.get(CloudServiceState, "images").next_probe_at = now_utc() - timedelta(seconds=1)
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return response(404, {"error": "not_found"})

    restored = cloud(postgres_database, handler)
    restored.ensure_available()
    assert len(calls) == 1 and calls[0]["operation"] == "inspect"
    assert calls[0]["arguments"]["key"] == "uploads/health/cloud-service-probe.png"
    with gate.sessions() as session:
        assert public_status(session)["state"] == "ready"


def test_single_probe_lease_and_stale_success_cannot_clear_new_failure(postgres_database):
    gate = CloudGate(postgres_database.sessions)
    gate.pause("debt", now=now_utc() - timedelta(minutes=10))
    with ThreadPoolExecutor(max_workers=8) as pool:
        tokens = list(pool.map(lambda _: gate.claim_probe(), range(8)))
    assert sum(t is not None for t in tokens) == 1
    token = next(t for t in tokens if t is not None)
    gate.pause("debt")
    assert gate.finish_probe(token, healthy=True) is False
    with pytest.raises(CloudPaused):
        gate.check()


@pytest.mark.parametrize(
    "status,payload",
    [(404, {"error": "unexpected"}), (500, {"error": "not_found"}), (200, {"ok": True})],
)
def test_probe_uncertain_success_keeps_pause(postgres_database, status, payload):
    gate = CloudGate(postgres_database.sessions)
    gate.pause("debt", now=now_utc() - timedelta(minutes=10))
    # 未知404/一般200都不能假定OSS恢复。
    client = cloud(postgres_database, lambda _: response(status, payload))
    with pytest.raises(CloudPaused):
        client.ensure_available()
    with gate.sessions() as session:
        state = public_status(session)
        assert state["reason_code"] == "debt"
        assert state["next_probe_at"] > now_utc()


def test_authenticated_status_endpoint_never_probes_cloud(login_client, client, postgres_database):
    assert client.get("/api/system/cloud-images").status_code == 401
    CloudGate(postgres_database.sessions).pause("debt")
    result = login_client().get("/api/system/cloud-images")
    assert result.status_code == 200
    assert set(result.json()) == {
        "state",
        "reason_code",
        "message",
        "paused_at",
        "next_probe_at",
        "last_probe_at",
        "recovered_at",
    }
    assert result.json()["reason_code"] == "debt"


class Adapter:
    def __init__(self, image=False):
        self.search_calls = self.analyze_calls = 0
        self.image = image

    async def search(self, pn):
        self.search_calls += 1
        return SearchResult(evidence=[Evidence(title=pn, url=SOURCE)])

    async def analyze(self, pn, evidence):
        self.analyze_calls += 1
        return AnalysisResult(
            fields=[
                FieldProposal(
                    field="good_title",
                    value="SAFE-PN-1 风扇",
                    confidence=0.95,
                    source_urls=[SOURCE],
                )
            ],
            images=[
                ImageProposal(url="https://example.com/part.png", source_url=SOURCE, confidence=0.9)
            ]
            if self.image
            else [],
        )


class PausingImages:
    def __init__(self, gate, stage):
        self.gate, self.stage = gate, stage
        self.paused = False

    async def discover_images(self, url):
        if self.stage == "discover" and not self.paused:
            self.paused = True
            raise self.gate.pause("debt")
        return ["https://example.com/part.png"]

    async def import_image(self, claim, item):
        if self.stage == "import" and not self.paused:
            self.paused = True
            raise self.gate.pause("debt")
        return {"status": "candidate", "source_url": item["source_url"]}


@pytest.mark.parametrize("stage", ["discover", "import"])
@pytest.mark.parametrize("starting_attempts", [0, 2])
def test_same_run_resume_skips_completed_model_calls_and_preserves_human(
    postgres_database, users, stage, starting_attempts
):
    pn_id = new_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        session.scalar(select(AgentJob)).attempts = starting_attempts
    gate = CloudGate(postgres_database.sessions)
    adapter = Adapter(image=stage == "import")
    images = PausingImages(gate, stage)
    assert run_once(postgres_database.sessions, adapter, image_importer=images)
    with postgres_database.sessions.begin() as session:
        job = session.scalar(select(AgentJob))
        run = session.scalar(select(AgentRun))
        assert job.status == "queued" and run.status == "waiting_cloud"
        assert job.attempts == run.attempt == starting_attempts + 1
        assert claim_research(session, 0.7) is None
        old_run_id = run.id
        pn = session.get(PN, pn_id)
        good = next(sku for sku in pn.skus if sku.grade == "good")
        if stage == "import":
            assert good.title == "SAFE-PN-1 风扇"
        good.title = "人工核实标题"
        record_manual_fields(pn, ["good_title"])
    resume(gate)
    assert run_once(postgres_database.sessions, adapter, image_importer=images)
    with postgres_database.sessions() as session:
        job = session.scalar(select(AgentJob))
        run = session.scalar(select(AgentRun))
        assert run.id == old_run_id and run.status == "done" and job.status == "done"
        assert job.attempts == starting_attempts + 1
        assert session.scalar(select(func.count()).select_from(AgentRun)) == 1
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == "人工核实标题"
    assert adapter.search_calls == 1 and adapter.analyze_calls == 1


def test_resume_rechecks_stale_approval_of_condition_copy_without_new_model_calls(
    postgres_database, users
):
    pn_id = new_pn(postgres_database, users)
    gate = CloudGate(postgres_database.sessions)
    adapter = Adapter(image=True)
    images = PausingImages(gate, "import")
    assert run_once(postgres_database.sessions, adapter, image_importer=images)
    with postgres_database.sessions.begin() as session:
        run = session.scalar(select(AgentRun))
        checkpoint = deepcopy(run.result["_checkpoint"])
        assert checkpoint["next_node"] is None
        fields = checkpoint["state"]["fields"]
        assert fields[0]["eligible"] is True
        # 老版本已经完成评分。断点恢复时不会重跑图中的评分节点。
        fields.append(
            {**fields[0], "field": "bad_description", "value": "坏件 · SAFE-PN-1，具体故障未知"}
        )
        run.result = {**run.result, "_checkpoint": checkpoint}

    resume(gate)
    assert run_once(postgres_database.sessions, adapter, image_importer=images)
    assert adapter.search_calls == adapter.analyze_calls == 1
    with postgres_database.sessions() as session:
        run = session.scalar(select(AgentRun))
        assert run.status == "done"
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == "SAFE-PN-1 风扇"
        assert not next(sku for sku in pn.skus if sku.grade == "bad").description
        assert run.result["applied_fields"] == ["good_title"]
        assert run.result["skipped_fields"] == ["bad_description"]
        stale = run.result["fields"][1]
        assert stale["eligible"] is False and "商品文案只写型号与规格" in stale["adjustments"]
        assert pn.fill_status == "needs_review"


def old_ordinary_jobs(database, users, at, *, count=1):
    """批量积压早于云中断时间，复现真实队列中的恢复任务排尾问题。"""
    with database.sessions.begin() as session:
        pns = [
            PN(
                pn_norm=f"OLD-QUEUE-{index}",
                pn_display=f"OLD-QUEUE-{index}",
                created_by=users["admin"].id,
                skus=[SKU(grade="good"), SKU(grade="bad")],
            )
            for index in range(count)
        ]
        session.add_all(pns)
        session.flush()
        jobs = [
            enqueue_manual(session, pn, now=at + timedelta(microseconds=index))[0]
            for index, pn in enumerate(pns)
        ]
        return [(job.id, job.pn_id) for job in jobs]


def waiting_research(database, users, *, previous_attempts=0):
    new_pn(database, users)
    at = now_utc()
    with database.sessions.begin() as session:
        session.scalar(select(AgentJob)).attempts = previous_attempts
        first = claim_research(session, 0.7, now=at)
        assert defer_research(session, first, CloudPaused("unavailable"), now=at)
    return first, at


@pytest.mark.parametrize("previous_attempts", [0, 2])
def test_cloud_resume_precedes_large_old_queue_and_preserves_run_attempt(
    postgres_database, users, previous_attempts
):
    first, at = waiting_research(postgres_database, users, previous_attempts=previous_attempts)
    ordinary = old_ordinary_jobs(postgres_database, users, at - timedelta(days=1), count=512)
    with postgres_database.sessions.begin() as session:
        resumed = claim_research(session, 0.7, now=at)
        assert resumed.id == first.id and resumed.run_id == first.run_id
        assert resumed.resumed and resumed.attempt == first.attempt == previous_attempts + 1
        assert resumed.lease_token != first.lease_token
        assert session.get(AgentJob, first.id).available_at == at
        assert session.scalar(select(func.count()).select_from(AgentRun)) == 1
    # 正在恢复的任务持有有效租约；剩余普通队列仍能按原时间顺序领取。
    with postgres_database.sessions.begin() as session:
        normal = claim_research(session, 0.7, now=at)
        assert normal.id == ordinary[0][0] and not normal.resumed and normal.attempt == 1
        assert session.get(AgentJob, first.id).attempts == first.attempt


def test_cloud_resume_priority_does_not_bypass_future_available_at(postgres_database, users):
    first, at = waiting_research(postgres_database, users)
    ordinary = old_ordinary_jobs(postgres_database, users, at - timedelta(days=1))
    with postgres_database.sessions.begin() as session:
        session.get(AgentJob, first.id).available_at = at + timedelta(seconds=60)
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7, now=at).id == ordinary[0][0]
        assert claim_research(session, 0.7, now=at) is None
        assert session.get(AgentRun, first.run_id).status == "waiting_cloud"
    with postgres_database.sessions.begin() as session:
        resumed = claim_research(session, 0.7, now=at + timedelta(seconds=60))
        assert resumed.run_id == first.run_id and resumed.attempt == 1 and resumed.resumed


def test_cloud_resume_priority_keeps_requested_pn_filter(postgres_database, users):
    first, at = waiting_research(postgres_database, users)
    ordinary = old_ordinary_jobs(postgres_database, users, at - timedelta(days=1))
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7, now=at, pn_ids=[ordinary[0][1]])
        assert claim.id == ordinary[0][0]
        assert session.get(AgentRun, first.run_id).status == "waiting_cloud"
        assert session.get(AgentJob, first.id).attempts == 1


def test_cloud_resume_loses_priority_after_real_business_failure(postgres_database, users):
    first, at = waiting_research(postgres_database, users)
    ordinary = old_ordinary_jobs(postgres_database, users, at - timedelta(days=1))
    with postgres_database.sessions.begin() as session:
        resumed = claim_research(session, 0.7, now=at)
        fail_research(session, resumed, "合成来源校验失败", now=at)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7, now=at + timedelta(seconds=10))
        assert claim.id == ordinary[0][0] and not claim.resumed
        assert session.get(AgentRun, first.run_id).status == "failed"
        assert session.get(AgentJob, first.id).attempts == 1


def test_two_claimers_resume_waiting_job_once_and_keep_ordinary_progress(postgres_database, users):
    first, at = waiting_research(postgres_database, users)
    ordinary = old_ordinary_jobs(postgres_database, users, at - timedelta(days=1))

    def claim_one():
        with postgres_database.sessions.begin() as session:
            return claim_research(session, 0.7, now=at)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: claim_one(), range(2)))
    assert {claim.id for claim in claims} == {first.id, ordinary[0][0]}
    resumed = next(claim for claim in claims if claim.id == first.id)
    assert resumed.run_id == first.run_id and resumed.attempt == 1 and resumed.resumed
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AgentRun)) == 2
        assert session.get(AgentJob, first.id).attempts == 1


def test_expired_claim_parks_without_spending_another_attempt(postgres_database, users):
    new_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
        session.get(AgentJob, claim.id).locked_until = now_utc() - timedelta(minutes=10)
    gate = CloudGate(postgres_database.sessions)
    gate.pause("debt")
    assert park_expired_jobs(postgres_database.sessions) == 1
    assert park_expired_jobs(postgres_database.sessions) == 0
    resume(gate)
    with postgres_database.sessions.begin() as session:
        continued = claim_research(session, 0.7)
        assert continued.run_id == claim.run_id and continued.attempt == 1
        assert defer_research(session, claim, CloudPaused("debt")) is False


def test_thumbnail_cloud_deferral_refunds_exactly_once(postgres_database, users):
    pn_id = new_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        image = Image(
            pn_id=pn_id,
            file_no=1,
            filename="SAFE-PN-1_1.png",
            oss_key="img/test/one.png",
            width=1,
            height=1,
            bytes=1,
            sha256="a" * 64,
            content_type="image/png",
            source="upload",
            sort_order=0,
        )
        session.add(image)
        session.flush()
        enqueue_thumbnail(session, image)
    with postgres_database.sessions.begin() as session:
        claim = claim_job(session)
        assert claim.attempts == 1
        assert defer_job(session, claim, CloudPaused("debt"))
    with postgres_database.sessions.begin() as session:
        assert not defer_job(session, claim, CloudPaused("debt"))
        again = claim_job(session)
        assert again.id == claim.id and again.attempts == 1


def test_upload_intent_keeps_original_identity_and_budget_on_cloud_pause(postgres_database, users):
    import io

    from PIL import Image as PillowImage

    from app.models import UploadIntent, UploadSession
    from app.services.cloud_images import FakeCloudImages
    from app.services.registration import recover_one
    from app.services.storage import MemoryStorage

    pn_id = new_pn(postgres_database, users)
    data = io.BytesIO()
    PillowImage.new("RGB", (20, 10), "blue").save(data, "PNG")
    storage = MemoryStorage()
    storage.put_if_absent("uploads/test/resume.png", data.getvalue(), "image/png")
    cloud = FakeCloudImages(storage)
    info = cloud.inspect("uploads/test/resume.png", "image/png")
    with postgres_database.sessions.begin() as session:
        image = Image(
            pn_id=pn_id,
            file_no=1,
            filename="SAFE-PN-1_1.png",
            oss_key=f"img/{pn_id}/SAFE-PN-1_1.png",
            width=info.width,
            height=info.height,
            bytes=info.bytes,
            sha256=info.sha256,
            content_type=info.content_type,
            source="upload",
            status="processing",
            sort_order=0,
        )
        ticket = UploadSession(
            user_id=users["admin"].id,
            target_pn_id=pn_id,
            staging_key="uploads/test/resume.png",
            filename="resume.png",
            bytes=info.bytes,
            content_type=info.content_type,
            expires_at=now_utc() + timedelta(hours=1),
        )
        session.add_all([image, ticket])
        session.flush()
        intent = UploadIntent(upload_id=ticket.id, image_id=image.id, source_etag=info.source_etag)
        session.add(intent)
        session.flush()
        upload_id, image_id = ticket.id, image.id
    original_copy = cloud.copy

    def paused(*args, **kwargs):
        raise CloudPaused("debt")

    cloud.copy = paused
    assert recover_one(postgres_database.sessions, cloud, storage)
    with postgres_database.sessions() as session:
        intent = session.get(UploadIntent, upload_id)
        assert intent.status == "prepared" and intent.attempts == 0
        assert session.get(Image, image_id).status == "processing"
    cloud.copy = original_copy
    assert recover_one(postgres_database.sessions, cloud, storage)
    with postgres_database.sessions() as session:
        intent = session.get(UploadIntent, upload_id)
        image = session.get(Image, image_id)
        assert intent.status == "done" and intent.attempts == 1
        assert image.status == "gallery" and image.file_no == 1
        assert storage.objects[image.oss_key] == data.getvalue()
        assert session.get(UploadSession, upload_id).consumed_image_id == image_id


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_platform_errors_pause_without_consuming_business_attempts(postgres_database, status):
    client = cloud(
        postgres_database, lambda _: response(status, {"ErrorCode": "PlatformUnavailable"})
    )
    with pytest.raises(CloudPaused) as error:
        client.inspect("uploads/a/b", "image/png")
    assert error.value.reason_code == "unavailable"
    with postgres_database.sessions() as session:
        assert public_status(session)["state"] == "paused"
