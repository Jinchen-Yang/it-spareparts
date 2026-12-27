"""控制异常通过公开 worker/图片导入入口终结请求，不降为普通图片失败。"""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from research_test_helpers import request_research
from sqlalchemy import select
from test_research_images import PHOTO, SOURCE, RecordedCloud, clean, watermarked

from app.agents.contracts import (
    AnalysisResult,
    Evidence,
    FieldProposal,
    ImageProposal,
    ResearchError,
    SearchResult,
)
from app.agents.images import CloudResearchImages
from app.agents.jobs import claim_research
from app.agents.manual_requests import check_outbound
from app.agents.worker import process_claim
from app.catalog_task_models import CatalogQueueState
from app.models import PN, AgentJob, AgentRun, Image, ManualResearchRequest, now_utc
from app.services.cloud_service import CloudPaused
from app.services.storage import MemoryStorage


class ImageResearch:
    async def search(self, pn):
        return SearchResult(evidence=[Evidence(title=pn, url=SOURCE)])

    async def analyze(self, pn, evidence):
        return AnalysisResult(
            fields=[
                FieldProposal(
                    field="brand", value="已保存品牌", confidence=0.95, source_urls=[SOURCE]
                )
            ],
            images=[ImageProposal(url=PHOTO, source_url=SOURCE, confidence=0.95)],
        )


def start(login_client, database):
    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-IMAGE-1"}).json()["id"])
    result = request_research(client, pn_id)
    with database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    return pn_id, UUID(result["job"]["manual_request_id"]), claim


def pause(database):
    with database.sessions.begin() as session:
        session.get(CatalogQueueState, 1).research_paused = True


@pytest.mark.parametrize("phase", ["discovery", "import", "visual", "cleanup"])
def test_budget_exhaustion_in_image_stages_fails_without_retry(
    login_client, postgres_database, phase
):
    pn_id, request_id, claim = start(login_client, postgres_database)

    def exhaust(stage):
        if phase == stage:
            check_outbound("images", reserve_tokens=24001)

    class Cloud(RecordedCloud):
        def discover_remote_images(self, source_url):
            exhaust("discovery")
            return super().discover_remote_images(source_url)

        def import_remote_image(self, url, staging_key):
            exhaust("import")
            return super().import_remote_image(url, staging_key)

        def clean_remote_image(self, *args, **kwargs):
            exhaust("cleanup")
            return super().clean_remote_image(*args, **kwargs)

    class Inspector:
        async def inspect(self, url, **context):
            exhaust("visual")
            return watermarked() if phase == "cleanup" else clean()

    storage = MemoryStorage("https://offline-oss.example")
    cloud = Cloud(storage)
    importer = CloudResearchImages(postgres_database.sessions, cloud, storage, Inspector())
    try:
        asyncio.run(process_claim(postgres_database.sessions, claim, ImageResearch(), importer))
    finally:
        importer.close()
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, claim.id)
        assert job.status == "failed" and job.attempts == 1
        assert job.lease_token is None and job.locked_until is None
        assert "预算不足" in job.error
        assert session.get(ManualResearchRequest, request_id).status == "failed"
        assert session.get(AgentRun, claim.run_id).status == "failed"
        assert session.get(PN, pn_id).brand == ("" if phase == "discovery" else "已保存品牌")
        images = session.scalars(select(Image)).all()
        if phase == "cleanup":
            assert len(images) == 1 and images[0].status == "candidate"
            assert images[0].oss_key in storage.objects
        else:
            assert images == []
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7) is None


@pytest.mark.parametrize("phase", ["visual", "cleanup", "last_image", "cloud_pause"])
def test_db_pause_during_image_processing_cancels_and_preserves_results(
    login_client, postgres_database, phase
):
    pn_id, request_id, claim = start(login_client, postgres_database)

    class Cloud(RecordedCloud):
        def import_remote_image(self, *args, **kwargs):
            if phase == "cloud_pause":
                pause(postgres_database)
                raise CloudPaused("unavailable")
            return super().import_remote_image(*args, **kwargs)

        def recognition(self, *args, **kwargs):
            result = super().recognition(*args, **kwargs)
            if phase == "visual":
                pause(postgres_database)
            return result

        def clean_remote_image(self, *args, **kwargs):
            result = super().clean_remote_image(*args, **kwargs)
            if phase == "cleanup":
                pause(postgres_database)
            return result

    class Inspector:
        async def inspect(self, url, **context):
            return watermarked() if phase == "cleanup" else clean()

    storage = MemoryStorage("https://offline-oss.example")
    cloud = Cloud(storage)
    if phase == "last_image":
        cloud.after_copy = lambda: pause(postgres_database)
    importer = CloudResearchImages(postgres_database.sessions, cloud, storage, Inspector())
    try:
        asyncio.run(process_claim(postgres_database.sessions, claim, ImageResearch(), importer))
    finally:
        importer.close()
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, claim.id)
        assert job.status == "cancelled" and job.attempts == 1
        assert job.lease_token is None and job.locked_until is None
        assert session.get(ManualResearchRequest, request_id).status == "cancelled"
        run = session.get(AgentRun, claim.run_id)
        assert run.status == "expired" and run.result["fields"]
        assert session.get(PN, pn_id).brand == "已保存品牌"
        images = session.scalars(select(Image)).all()
        if phase == "cleanup":
            assert len(images) == 1 and images[0].status == "candidate"
            assert images[0].oss_key in storage.objects
        elif phase == "last_image":
            assert len(images) == 1 and images[0].status == "processing"
            assert images[0].oss_key in storage.objects
        else:
            assert images == []


def test_old_worker_exception_preserves_valid_reclaimed_run(login_client, postgres_database):
    _, request_id, claim = start(login_client, postgres_database)
    reclaimed = []

    class OldWorker(ImageResearch):
        async def search(self, pn):
            with postgres_database.sessions.begin() as session:
                session.get(AgentJob, claim.id).locked_until = now_utc() - timedelta(seconds=1)
            with postgres_database.sessions.begin() as session:
                reclaimed.append(claim_research(session, 0.7))
            raise ResearchError("原 worker 的离线响应失败")

    asyncio.run(process_claim(postgres_database.sessions, claim, OldWorker()))
    fresh = reclaimed[0]
    assert fresh is not None and fresh.lease_token != claim.lease_token
    assert fresh.run_id != claim.run_id and fresh.attempt == 2
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, claim.id)
        assert job.status == "running" and job.lease_token == fresh.lease_token
        assert session.get(ManualResearchRequest, request_id).status == "running"
        assert session.get(AgentRun, fresh.run_id).status == "running"
