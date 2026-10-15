"""人工请求通过真实 PostgreSQL 额度与离线供应商录制验证 token 单位。"""

import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from app.agents.adapters import HTTPResearch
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


def start(client):
    pn_id = client.post("/api/pn", json={"pn_display": PN_CODE}).json()["id"]
    request_id = uuid4()
    response = client.post(
        f"/api/pn/{pn_id}/refill",
        json={"request_id": str(request_id), "capabilities": ["text"]},
    )
    assert response.status_code == 202, response.text
    return UUID(pn_id), request_id, UUID(response.json()["job"]["id"])


def test_default_budget_accepts_search_then_10000_chinese_evidence(
    login_client, postgres_database
):
    pn_id, request_id, job_id = start(login_client())
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if "tools" in body:
            return reply(
                completion(
                    tokens=2000,
                    web_search=[
                        {"title": PN_CODE, "link": SOURCE, "content": "规" * 10000}
                    ],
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
def test_failed_search_leaves_one_budgeted_retry(
    login_client, postgres_database, search_provider
):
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
                        "search_info": {
                            "search_results": [{"title": PN_CODE, "url": SOURCE}]
                        },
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
