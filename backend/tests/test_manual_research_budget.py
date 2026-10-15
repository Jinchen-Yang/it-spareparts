"""人工请求通过真实 PostgreSQL 额度与离线供应商录制验证 token 单位。"""

import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from app.agents.adapters import HTTPResearch
from app.agents.contracts import ResearchBudgetExceeded
from app.agents.images import HTTPWatermarkInspector
from app.agents.jobs import claim_research
from app.agents.manual_requests import ManualExecution, execution_context
from app.agents.worker import run_once
from app.config import Settings
from app.models import PN, AgentJob, ManualResearchRequest, now_utc

PN_CODE = "BUDGET-PN-123"
SOURCE = "https://example.com/products/budget-pn-123"


def settings(**overrides):
    return Settings(
        **{
            "search_model_provider": "glm",
            "search_model_name": "glm-4-air",
            "search_model_api_key": "synthetic-only",
            "text_model_provider": "deepseek",
            "text_model_name": "deepseek-chat",
            "text_model_api_key": "synthetic-only",
            **overrides,
        }
    )


def completion(content="检索摘要", *, tokens=100, **extra):
    return {
        "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {"total_tokens": tokens},
        **extra,
    }


def reply(data):
    return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))


def start(client, *, capabilities=("text",)):
    pn_id = client.post("/api/pn", json={"pn_display": PN_CODE}).json()["id"]
    request_id = uuid4()
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={"request_id": str(request_id), "capabilities": list(capabilities)},
    )
    assert response.status_code == 202, response.text
    return UUID(pn_id), request_id, UUID(response.json()["job"]["id"])


@pytest.mark.parametrize(
    "provider,model,count,per_image,overrides",
    [
        (*case, {})
        for case in [
            ("deepseek", "deepseek-flash", 0, 1024),
            ("deepseek", "deepseek-flash", 1, 1024),
            ("deepseek", "deepseek-flash", 2, 1024),
            ("deepseek", "deepseek-flash", 5, 1024),
            ("deepseek", "deepseek-v4-flash-vision-exp", 2, 1024),
            ("qwen", "qwen3-vl-plus", 2, 16386),
            ("qwen", "qwen3-vl-flash", 1, 16386),
            ("glm", "glm-4.6v", 2, 16386),
            ("deepseek", "custom-vision", 1, 16386),
            ("qwen", "custom-vision", 1, 16386),
        ]
    ]
    + [
        ("glm", "glm-4.6v", 2, 24000, {"research_unknown_image_tokens": 24000}),
        (
            "qwen",
            "qwen3-vl-plus",
            1,
            24000,
            {
                "research_unknown_image_tokens": 24000,
                "vision_model_base_url": "https://tenant.cn-beijing.fc.aliyuncs.com/v1",
            },
        ),
        (
            "qwen",
            "qwen3-vl-plus",
            1,
            16386,
            {
                "research_unknown_image_tokens": 24000,
                "vision_model_base_url": "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            },
        ),
        (
            "deepseek",
            "deepseek-flash",
            1,
            24000,
            {
                "research_unknown_image_tokens": 24000,
                "vision_model_base_url": "https://proxy.example/v1",
            },
        ),
    ],
)
def test_vision_reserves_each_image_block_before_http(
    login_client, postgres_database, test_app, provider, model, count, per_image, overrides
):
    client = login_client()
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 500000}
    )
    _, request_id, _ = start(client, capabilities=("images",))
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    calls = []

    def handler(request):
        calls.append(request)
        with postgres_database.sessions() as session:
            row = session.get(ManualResearchRequest, request_id)
            # 独立于文本启发式的上下界；URL JSON 的短文本不能代替视觉预留。
            assert per_image * count + 128 < row.reserved_tokens < per_image * count + 1500
            assert row.settled_tokens == 0
        return reply({"usage": {}})

    adapter = HTTPResearch(
        settings(
            vision_model_provider=provider,
            vision_model_name=model,
            vision_model_api_key="synthetic-only",
            **overrides,
        ),
        transport=httpx.MockTransport(handler),
    )
    image = {"type": "image_url", "image_url": {"url": "https://example.com/same.jpg"}}
    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "https://example.com/text.jpg"},
                    *[image] * min(count, 1),
                ],
            },
            {"role": "user", "content": [image] * max(0, count - 1)},
        ],
        "max_tokens": 128,
    }

    async def run():
        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            await adapter._request("vision", payload)

    asyncio.run(run())
    assert len(calls) == 1
    with postgres_database.sessions() as session:
        row = session.get(ManualResearchRequest, request_id)
        assert per_image * count + 128 < row.reserved_tokens < per_image * count + 1500


def test_two_image_estimate_exhausts_budget_before_http(login_client, postgres_database):
    _, request_id, _ = start(login_client(), capabilities=("images",))
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    calls = []
    inspector = HTTPWatermarkInspector(
        settings(
            vision_model_provider="qwen",
            vision_model_name="qwen3-vl-plus",
            vision_model_api_key="synthetic-only",
        ),
        transport=httpx.MockTransport(lambda request: calls.append(request)),
    )

    async def run():
        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            await inspector.inspect(
                "https://example.com/derived.jpg",
                pn=PN_CODE,
                reference={},
                original_url="https://example.com/original.jpg",
            )

    with pytest.raises(ResearchBudgetExceeded):
        asyncio.run(run())
    assert calls == []
    with postgres_database.sessions() as session:
        row = session.get(ManualResearchRequest, request_id)
        assert row.reserved_tokens == row.settled_tokens == row.external_calls == 0


def test_measured_vision_usage_replaces_image_reservation(login_client, postgres_database):
    _, request_id, _ = start(login_client(), capabilities=("images",))
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    adapter = HTTPResearch(
        settings(
            vision_model_provider="deepseek",
            vision_model_name="deepseek-flash",
            vision_model_api_key="synthetic-only",
        ),
        transport=httpx.MockTransport(lambda request: reply({"usage": {"total_tokens": 1234}})),
    )

    async def run():
        with execution_context(ManualExecution(postgres_database.sessions, claim)):
            await adapter._request(
                "vision",
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": "https://example.com/image.jpg"},
                                }
                            ],
                        }
                    ]
                },
            )

    asyncio.run(run())
    with postgres_database.sessions() as session:
        row = session.get(ManualResearchRequest, request_id)
        assert row.reserved_tokens == 0
        assert row.settled_tokens == 1234


def test_replay_ignores_client_budget_and_new_server_budget(
    login_client, postgres_database, test_app, users
):
    client = login_client()
    pn_id, request_id, job_id = start(client)
    # 使用 #44 的正文算法重建历史摘要，验证升级前请求也能重放。
    old_body = {
        "actor_id": str(users["admin"].id),
        "pn_id": str(pn_id),
        "capabilities": ["text"],
        "budget_tokens": 24000,
        "max_searches": 2,
        "retry_of_id": None,
    }
    old_digest = hashlib.sha256(json.dumps(old_body, sort_keys=True).encode()).hexdigest()
    with postgres_database.sessions.begin() as session:
        session.get(ManualResearchRequest, request_id).body_hash = old_digest
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 48000}
    )
    for budget in (None, 1, 100000):
        replay = client.post(
            f"/api/pn/{pn_id}/refill",
            json={"request_id": str(request_id), "capabilities": ["text"], "budget_tokens": budget},
        )
        assert replay.status_code == 202, replay.text
        assert not replay.json()["created"]
        assert replay.json()["job"]["id"] == str(job_id)
    with postgres_database.sessions() as session:
        assert session.get(ManualResearchRequest, request_id).budget_tokens == 24000
    # 不重叠能力的新请求读取新配置，兼容预算既不能提高也不能压低服务端值。
    fresh = client.post(
        f"/api/pn/{pn_id}/refill",
        json={"request_id": str(uuid4()), "capabilities": ["images"], "budget_tokens": 1},
    )
    assert fresh.status_code == 202, fresh.text
    with postgres_database.sessions() as session:
        row = session.get(ManualResearchRequest, UUID(fresh.json()["job"]["manual_request_id"]))
        assert row.budget_tokens == 48000


def test_retry_uses_server_budget_and_replays_across_config_changes(
    login_client, postgres_database, test_app
):
    client = login_client()
    pn_id, _, job_id = start(client)
    with postgres_database.sessions.begin() as session:
        job = session.get(AgentJob, job_id)
        job.status = "failed"
        session.get(ManualResearchRequest, job.manual_request_id).status = "failed"
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 12000}
    )
    request_id = uuid4()
    body = {
        "job_id": str(job_id),
        "request_id": str(request_id),
        "capabilities": ["text"],
        "budget_tokens": 100000,
    }
    response = client.post(f"/api/pn/{pn_id}/retry-research", json=body)
    assert response.status_code == 202, response.text
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 48000}
    )
    replay = client.post(f"/api/pn/{pn_id}/retry-research", json={**body, "budget_tokens": 1})
    assert replay.status_code == 202, replay.text
    assert not replay.json()["created"]
    assert replay.json()["job"]["id"] == response.json()["job"]["id"]
    with postgres_database.sessions() as session:
        assert session.get(ManualResearchRequest, request_id).budget_tokens == 12000


def test_configured_budget_stops_worker_before_first_http(
    login_client, postgres_database, test_app
):
    client = login_client()
    test_app.state.settings = test_app.state.settings.model_copy(
        update={"research_budget_tokens": 1000}
    )
    _, request_id, job_id = start(client)
    calls = []
    # worker 自身配置即使不同，也只能消费该请求创建时已固化的服务端额度。
    adapter = HTTPResearch(
        settings(), transport=httpx.MockTransport(lambda request: calls.append(request))
    )
    assert run_once(postgres_database.sessions, adapter)
    assert calls == []
    with postgres_database.sessions() as session:
        job = session.get(AgentJob, job_id)
        assert job.status == "failed" and job.attempts == 1
        row = session.get(ManualResearchRequest, request_id)
        assert row.budget_tokens == 1000
        assert row.status == "failed" and row.external_calls == 0


def test_default_budget_accepts_search_then_10000_chinese_evidence(login_client, postgres_database):
    pn_id, request_id, job_id = start(login_client())
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if "tools" in body:
            return reply(
                completion(
                    tokens=2000,
                    web_search=[{"title": PN_CODE, "link": SOURCE, "content": "规" * 10000}],
                )
            )
        assert body["max_tokens"] == 8192
        assert len(json.loads(body["messages"][1]["content"])["evidence"][0]["snippet"]) == 10000
        return reply(
            completion(
                json.dumps(
                    {
                        "fields": [
                            {
                                "field": "brand",
                                "value": "示例品牌",
                                "confidence": 0.9,
                                "source_urls": [SOURCE],
                            }
                        ],
                        "images": [],
                    }
                ),
                tokens=12000,
            )
        )

    assert run_once(
        postgres_database.sessions, HTTPResearch(settings(), transport=httpx.MockTransport(handler))
    )
    assert len(calls) == 2
    with postgres_database.sessions() as session:
        assert session.get(PN, pn_id).brand == "示例品牌"
        assert session.get(AgentJob, job_id).status == "done"
        request = session.get(ManualResearchRequest, request_id)
        assert request.status == "done"
        assert request.budget_tokens == 24000
        assert request.reserved_tokens == 0
        assert request.settled_tokens == 14000


@pytest.mark.parametrize("search_provider", ["glm", "deepseek"])
def test_failed_search_leaves_one_budgeted_retry(login_client, postgres_database, search_provider):
    _, request_id, job_id = start(login_client())
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if search_provider == "deepseek" and "tools" in body:
            assert body["tools"][0]["max_uses"] == 1
        if len(calls) == 1:
            return httpx.Response(503)
        if "tools" in body:
            if search_provider == "deepseek":
                return reply(
                    {
                        "type": "message",
                        "stop_reason": "end_turn",
                        "content": [
                            {
                                "type": "web_search_tool_result",
                                "content": [
                                    {"type": "web_search_result", "title": PN_CODE, "url": SOURCE}
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 60, "output_tokens": 40},
                    }
                )
            return reply(
                completion(web_search=[{"title": PN_CODE, "link": SOURCE, "content": "规格"}])
            )
        return reply(completion('{"fields":[],"images":[]}'))

    adapter = HTTPResearch(
        settings(search_model_provider=search_provider), transport=httpx.MockTransport(handler)
    )
    assert run_once(postgres_database.sessions, adapter)
    with postgres_database.sessions.begin() as session:
        job = session.get(AgentJob, job_id)
        assert job.status == "queued" and job.attempts == 1
        job.available_at = now_utc() - timedelta(seconds=1)
        request = session.get(ManualResearchRequest, request_id)
        assert request.searches == 1
        # 未知是否收费的失败仍占额，不能把失败计量当作零费用。
        assert request.reserved_tokens > 0
    assert run_once(postgres_database.sessions, adapter)
    assert len(calls) == 3
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, job_id).status == "done"
        request = session.get(ManualResearchRequest, request_id)
        assert request.searches == 2
        assert request.external_calls == 3
        assert request.reserved_tokens > 0


def test_manual_dashscope_uses_parameters_for_output_limit(login_client, postgres_database):
    _, request_id, job_id = start(login_client())
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if "input" in body:
            assert "max_tokens" not in body
            assert body["parameters"]["max_tokens"] == 4096
            return reply(
                {
                    "output": {
                        **completion(),
                        "search_info": {"search_results": [{"title": PN_CODE, "url": SOURCE}]},
                    },
                    "usage": {"total_tokens": 100},
                }
            )
        return reply(completion('{"fields":[],"images":[]}'))

    assert run_once(
        postgres_database.sessions,
        HTTPResearch(
            settings(search_model_provider="qwen", search_model_name="qwen-plus"),
            transport=httpx.MockTransport(handler),
        ),
    )
    assert len(calls) == 2
    with postgres_database.sessions() as session:
        assert session.get(AgentJob, job_id).status == "done"
        assert session.get(ManualResearchRequest, request_id).reserved_tokens == 0
