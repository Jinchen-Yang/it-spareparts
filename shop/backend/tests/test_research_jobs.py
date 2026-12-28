"""真实 PostgreSQL 队列、租约、人工保护与接口，不访问模型服务。"""

import json
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from catalog_test_helpers import edit_pn
from research_test_helpers import request_body, request_research
from sqlalchemy import func, select

from app.agents.adapters import HTTPResearch
from app.agents.contracts import (
    AnalysisResult,
    Evidence,
    FieldProposal,
    ResearchError,
    SearchResult,
)
from app.agents.jobs import (
    apply_fields,
    claim_research,
    renew_research,
)
from app.agents.worker import run_once as execute_once
from app.config import Settings
from app.models import PN, SKU, AgentJob, AgentRun, now_utc
from app.services.catalog import research_context

SOURCE = "https://example.com/products/AI-PN-123"


class NoImages:
    async def discover_images(self, url):
        return []


def run_once(*args, **kwargs):
    kwargs.setdefault("image_importer", NoImages())
    return execute_once(*args, **kwargs)


class RecordedResearch:
    async def search(self, pn):
        return SearchResult(
            evidence=[Evidence(title=pn, url=SOURCE)], provider="recorded", model="search", tokens=7
        )

    async def analyze(self, pn, evidence):
        return AnalysisResult(
            fields=[
                FieldProposal(
                    field="brand", value="模型品牌", confidence=0.9, source_urls=[SOURCE]
                ),
                FieldProposal(
                    field="summary", value="模型描述", confidence=0.7, source_urls=[SOURCE]
                ),
                FieldProposal(
                    field="good_title", value="AI-PN-123 风扇",
                    confidence=0.95, source_urls=[SOURCE]
                ),
            ],
            provider="recorded",
            model="text",
            tokens=11,
        )


def create(client, **extra):
    result = client.post("/api/pn", json={"pn_display": "AI-PN-123", **extra})
    assert result.status_code == 201, result.text
    request_research(client, result.json()["id"])
    return UUID(result.json()["id"])


@pytest.mark.parametrize("include_valid_image", [False, True])
def test_malformed_model_image_preserves_text_and_records_retryable_failure(
    login_client, postgres_database, include_valid_image
):
    pn_id = create(login_client())
    good_image = {
        "url": "https://example.com/product.jpg",
        "source_url": SOURCE,
        "confidence": 0.9,
    }
    bad_image = {**good_image, "confidence": "high"}

    def handler(request):
        body = json.loads(request.content)
        content = json.dumps(
            {
                "fields": [
                    {
                        "field": "good_title",
                        "value": "AI-PN-123 机箱风扇",
                        "confidence": 0.95,
                        "source_urls": [SOURCE],
                    }
                ],
                "images": [bad_image, good_image] if include_valid_image else [bad_image],
            }
        )
        result = {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
            ],
        }
        if "tools" in body:
            result["web_search"] = [{"title": "AI-PN-123 风扇", "link": SOURCE}]
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(result).encode()))

    class RecordedImages:
        imported = []

        async def discover_images(self, url):
            return [good_image["url"]]

        async def import_image(self, claim, item):
            self.imported.append(item)
            return {"status": "candidate", "source_url": item["source_url"]}

    images = RecordedImages()
    adapter = HTTPResearch(
        Settings(
            search_model_provider="glm",
            search_model_name="recorded-search",
            search_model_api_key="test-secret",
            text_model_provider="deepseek",
            text_model_name="recorded-text",
            text_model_api_key="test-secret",
        ),
        transport=httpx.MockTransport(handler),
    )
    assert run_once(postgres_database.sessions, adapter, image_importer=images)
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert next(sku for sku in pn.skus if sku.grade == "good").title == "AI-PN-123 机箱风扇"
        run = session.scalar(select(AgentRun).where(AgentRun.pn_id == pn_id))
        job = session.scalar(select(AgentJob).where(AgentJob.pn_id == pn_id))
        assert run.status == "failed" and job.status == "queued" and job.attempts == 1
        assert run.result["applied_fields"] == ["good_title"]
        assert "文字结果已保留" in run.error
        failures = [item for item in run.result["image_results"] if item["status"] == "failed"]
        assert len(failures) == 1 and failures[0]["stage"] == "validate_image"
        assert failures[0]["validation"] == {
            "index": 0,
            "reason": "invalid_candidate",
            "error_types": ["float_type"],
        }
        classify = next(step for step in run.steps if step["node"] == "classify")
        assert classify["output"]["image_validation_errors"] == [failures[0]["validation"]]
        assert len(images.imported) == int(include_valid_image)
        assert pn.fill_status == "needs_review"


def test_missing_fields_contract_includes_copy_and_excludes_existing_or_manual_clear(
    login_client, postgres_database
):
    pn_id = create(login_client())
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        skus = {sku.grade: sku for sku in pn.skus}
        context = research_context(pn)
        assert set(context["sku_fields"]) == {
            "good_title",
            "good_description",
            "bad_title",
            "bad_description",
        }
        assert set(context["sku_fields"]) <= set(context["missing_fields"])
        skus["good"].title = "人工标题"
        skus["bad"].description = ""
        pn.ai_field_revisions = {"bad_description": 1}

    class MissingOnlyResearch(RecordedResearch):
        def with_context(self, context):
            self.context = context
            return self

        async def analyze(self, pn, evidence):
            assert self.context["sku_fields"]["good_title"] == "人工标题"
            assert "good_title" not in self.context["missing_fields"]
            assert "bad_description" not in self.context["missing_fields"]
            return AnalysisResult(
                fields=[
                    FieldProposal(
                        field=key, value="AI-PN-123 风扇 12V", confidence=0.9, source_urls=[SOURCE]
                    )
                    for key in self.context["sku_fields"]
                    if key in self.context["missing_fields"]
                ]
            )

    assert run_once(postgres_database.sessions, MissingOnlyResearch())
    with postgres_database.sessions() as session:
        pn = session.get(PN, pn_id)
        skus = {sku.grade: sku for sku in pn.skus}
        assert skus["good"].title == "人工标题"
        assert skus["bad"].description == ""
        assert skus["good"].description == "AI-PN-123 风扇 12V"
        assert skus["bad"].title == "AI-PN-123 风扇 12V"
        run = session.scalar(select(AgentRun).where(AgentRun.pn_id == pn_id))
        assert set(run.result["applied_fields"]) == {"good_description", "bad_title"}
        assert "qty_on_hand" not in str(run.snapshot["catalog"])


def test_only_manual_click_queues_once_and_same_request_replays(login_client, postgres_database):
    client = login_client()
    pn_id = UUID(client.post("/api/pn", json={"pn_display": "AI-PN-123"}).json()["id"])
    payload = request_body()
    first = client.post(f"/api/pn/{pn_id}/refill", json=payload)
    second = client.post(f"/api/pn/{pn_id}/refill", json=payload)
    assert first.status_code == second.status_code == 202
    assert first.json()["created"] and first.json()["job"]["id"] == second.json()["job"]["id"]
    with postgres_database.sessions() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(AgentJob).where(AgentJob.kind == "research")
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(SKU).where(SKU.pn_id == pn_id)) == 2


def test_worker_applies_each_field_and_keeps_initial_human_brand(login_client, postgres_database):
    client = login_client()
    pn_id = create(client, brand="人工品牌")
    assert run_once(postgres_database.sessions, RecordedResearch())
    assert not run_once(postgres_database.sessions, RecordedResearch())
    detail = client.get(f"/api/pn/{pn_id}").json()
    assert detail["brand"] == "人工品牌"
    assert detail["summary"] == ""
    good = next(item for item in detail["skus"] if item["grade"] == "good")
    assert good["title"] == "AI-PN-123 风扇" and good["qty_on_hand"] == 0
    history = client.get(f"/api/pn/{pn_id}/runs").json()
    run = history["runs"][0]
    assert history["latest_job"]["status"] == "done"
    assert run["cost_tokens"] == 18 and len(run["steps"]) == 7
    assert run["result"]["missing_image"] is True
    assert run["result"]["applied_fields"] == ["good_title"]
    assert client.get(f"/api/agent-runs/{run['id']}").status_code == 200


def test_zero_valid_sources_fail_the_attempt_and_keep_retry_budget(login_client, postgres_database):
    pn_id = create(login_client())

    class EmptySearch(RecordedResearch):
        async def search(self, pn):
            return SearchResult(provider="recorded", model="empty")

        async def analyze(self, pn, evidence):
            raise AssertionError("没有来源不得生成资料")

    assert run_once(postgres_database.sessions, EmptySearch())
    with postgres_database.sessions() as session:
        job = session.scalar(select(AgentJob).where(AgentJob.pn_id == pn_id))
        run = session.scalar(select(AgentRun).where(AgentRun.pn_id == pn_id))
        pn = session.get(PN, pn_id)
        assert job.status == "queued" and job.attempts == 1
        assert run.status == "failed" and "未包含可追溯" in run.error
        assert run.steps[-1]["node"] == "classify"
        assert not pn.brand and not pn.summary
        assert all(not sku.title and not sku.description for sku in pn.skus)


def test_human_edit_during_model_call_wins_without_blocking_other_fields(
    login_client, postgres_database
):
    client = login_client()
    pn_id = create(client)

    class Editing(RecordedResearch):
        async def analyze(self, pn, evidence):
            assert (
                edit_pn(client, f"/api/pn/{pn_id}", json={"summary": "人工描述"}).status_code == 200
            )
            return await super().analyze(pn, evidence)

    assert run_once(postgres_database.sessions, Editing())
    detail = client.get(f"/api/pn/{pn_id}").json()
    assert detail["summary"] == "人工描述" and detail["brand"] == "模型品牌"
    assert detail["fill_status"] == "confirmed"


def test_expired_worker_cannot_apply_and_attempts_stop_at_three(login_client, postgres_database):
    pn_id = create(login_client())
    initial = now_utc()
    with postgres_database.sessions.begin() as session:
        first = claim_research(session, 0.7, now=initial)
    with postgres_database.sessions.begin() as session:
        second = claim_research(session, 0.7, now=initial + timedelta(seconds=181))
        assert second.attempt == 2
        assert not renew_research(session, first)
        assert not apply_fields(session, first, {"fields": []})
    with postgres_database.sessions.begin() as session:
        third = claim_research(session, 0.7, now=initial + timedelta(seconds=362))
        assert third.attempt == 3
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7, now=initial + timedelta(seconds=543)) is None
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, first.id)
        assert job.status == "failed" and job.attempts == 3
        assert session.get(PN, pn_id).fill_status == "needs_review"
        assert all(run.status == "expired" for run in session.scalars(select(AgentRun)))


def test_failure_records_node_and_partial_tokens_then_retries(login_client, postgres_database):
    pn_id = create(login_client())

    class Fails(RecordedResearch):
        async def analyze(self, pn, evidence):
            raise ResearchError("文本模型暂不可用")

    run_once(postgres_database.sessions, Fails())
    with postgres_database.sessions() as session:
        run = session.scalar(select(AgentRun).where(AgentRun.pn_id == pn_id))
        assert run.status == "failed" and run.cost_tokens == 7
        assert run.steps[-1]["node"] == "classify" and run.steps[-1]["error"] == "文本模型暂不可用"
        assert session.get(AgentJob, run.job_id).status == "queued"


def test_finished_job_requires_another_explicit_request(login_client, postgres_database):
    client = login_client()
    pn_id = create(client)
    run_once(postgres_database.sessions, RecordedResearch())
    second = request_research(client, pn_id)
    assert second["created"] is True
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(AgentJob)) == 2


def test_auth_csrf_and_missing_pn(client, login_client):
    assert client.get("/api/pn/00000000-0000-0000-0000-000000000001/runs").status_code == 401
    user = login_client()
    assert (
        user.post(
            "/api/pn/00000000-0000-0000-0000-000000000001/refill", json=request_body()
        ).status_code
        == 404
    )
    pn_id = create(user)
    user.headers.pop("X-CSRF-Token")
    assert user.post(f"/api/pn/{pn_id}/refill", json=request_body()).status_code == 403


def test_valid_text_is_committed_before_cloud_image_failure(login_client, postgres_database):
    from app.agents.contracts import ImageProposal

    client = login_client()
    pn_id = create(client)

    class WithImage(RecordedResearch):
        async def analyze(self, pn, evidence):
            output = await super().analyze(pn, evidence)
            output.images = [
                ImageProposal(
                    url="https://example.com/photo.jpg", source_url=SOURCE, confidence=0.95
                )
            ]
            return output

    class BrokenCloud:
        async def discover_images(self, url):
            return ["https://example.com/photo.jpg"]

        async def import_image(self, claim, item):
            with postgres_database.sessions() as session:
                assert session.get(PN, pn_id).brand == "模型品牌"
            raise RuntimeError("upstream-key-must-not-leak")

    assert run_once(postgres_database.sessions, WithImage(), image_importer=BrokenCloud())
    history = client.get(f"/api/pn/{pn_id}/runs").json()
    run = history["runs"][0]
    assert run["status"] == "failed"
    assert history["latest_job"]["status"] == "queued"
    assert run["result"]["image_results"][0]["status"] == "failed"
    assert "upstream-key-must-not-leak" not in str(run)
    assert client.get(f"/api/pn/{pn_id}").json()["brand"] == "模型品牌"
