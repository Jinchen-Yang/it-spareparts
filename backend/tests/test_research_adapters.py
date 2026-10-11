"""提供商协议录制，网络关闭时也验证请求结构与可信来源边界。"""

import asyncio
import json

import httpx
import pytest

from app.agents.adapters import HTTPResearch, _tokens
from app.agents.contracts import Evidence, ResearchError
from app.config import Settings

SOURCE = "https://example.com/pn-1"


def settings(**overrides):
    return Settings(
        **{
            "search_model_provider": "glm",
            "search_model_name": "glm-4-air",
            "search_model_api_key": "search-secret",
            "text_model_provider": "deepseek",
            "text_model_name": "deepseek-chat",
            "text_model_api_key": "text-secret",
            **overrides,
        }
    )


def completion(content="检索摘要", **extra):
    return {
        "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {"total_tokens": 17},
        **extra,
    }


def reply(data):
    return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))


def test_glm_search_uses_provider_sources_not_urls_written_by_model():
    def handler(request):
        body = json.loads(request.content)
        assert str(request.url) == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
        assert request.headers["authorization"] == "Bearer search-secret"
        tool = body["tools"][0]["web_search"]
        assert tool["search_result"] and tool["require_search"]
        assert "PN-1" in tool["search_query"]
        return reply(
            completion(
                "https://fabricated.example/",
                web_search=[{"title": "产品", "link": SOURCE, "content": "规格"}],
            )
        )

    result = asyncio.run(
        HTTPResearch(settings(), transport=httpx.MockTransport(handler)).search("PN-1")
    )
    assert [str(item.url) for item in result.evidence] == [SOURCE]
    assert result.tokens == 17


def test_qwen_uses_native_dashscope_and_structured_search_results():
    def handler(request):
        body = json.loads(request.content)
        assert str(request.url).endswith("/api/v1/services/aigc/text-generation/generation")
        assert body["parameters"]["search_options"] == {
            "enable_source": True,
            "forced_search": True,
        }
        return reply(
            {
                "output": {
                    **completion(),
                    "search_info": {"search_results": [{"url": SOURCE, "title": "产品"}]},
                },
                "usage": {"total_tokens": 9},
            }
        )

    adapter = HTTPResearch(
        settings(search_model_provider="qwen", search_model_name="qwen-plus"),
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(adapter.search("PN-1"))
    assert result.evidence[0].snippet == "检索摘要"
    assert result.tokens == 9


@pytest.mark.parametrize(
    "overrides",
    [
        {"search_model_provider": "deepseek"},
        {"search_model_api_key": ""},
        {
            "search_model_provider": "qwen",
            "search_model_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        },
        {"search_model_base_url": "http://localhost:1234"},
    ],
)
def test_unsupported_search_fails_without_network(overrides):
    def handler(request):
        raise AssertionError("配置错误不能发送请求")

    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(settings(**overrides), transport=httpx.MockTransport(handler)).search(
                "PN-1"
            )
        )


def test_text_role_uses_its_own_provider_and_validates_write_allowlist():
    def handler(request):
        assert request.url.host == "api.deepseek.com"
        assert request.headers["authorization"] == "Bearer text-secret"
        body = json.loads(request.content)
        assert "tools" not in body
        assert body["response_format"] == {"type": "json_object"}
        return reply(
            completion(
                json.dumps(
                    {
                        "fields": [
                            {
                                "field": "brand",
                                "value": "品牌",
                                "confidence": 0.9,
                                "source_urls": [SOURCE],
                            }
                        ],
                        "images": [],
                    }
                )
            )
        )

    result = asyncio.run(
        HTTPResearch(settings(), transport=httpx.MockTransport(handler)).analyze(
            "PN-1", [Evidence(title="资料", url=SOURCE)]
        )
    )
    assert result.provider == "deepseek" and result.fields[0].field == "brand"


@pytest.mark.parametrize(
    "content",
    [
        '{"fields":[{"field":"qty_on_hand","value":"100","confidence":0.99}]}',
        '{"fields":[],"fields":[]}',
        '{"fields":[{"field":"brand","value":"x","confidence":NaN}]}',
        '```json\n{"fields":[]}\n```',
    ],
)
def test_malformed_or_privileged_model_output_rejected(content):
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(), transport=httpx.MockTransport(lambda r: reply(completion(content)))
            ).analyze("PN-1", [])
        )


def test_upstream_error_never_leaks_key_body_or_redirects():
    for response in [
        httpx.Response(500, text="secret-key"),
        httpx.Response(302, headers={"location": "https://evil.example"}),
        httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"secret-key")
        ),
    ]:
        with pytest.raises(ResearchError) as error:
            asyncio.run(
                HTTPResearch(settings(), transport=httpx.MockTransport(lambda r: response)).search(
                    "PN-1"
                )
            )
        assert "secret-key" not in str(error.value)


def test_large_slow_or_truncated_response_rejected():
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(),
                transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, stream=httpx.ByteStream(b"x" * (512 * 1024 + 1)))
                ),
            ).search("PN-1")
        )
    truncated = completion()
    truncated["choices"][0]["finish_reason"] = "length"
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(), transport=httpx.MockTransport(lambda r: reply(truncated))
            ).search("PN-1")
        )


def test_native_usage_without_total_preserves_reported_input_and_output():
    assert _tokens({"usage": {"input_tokens": 10, "output_tokens": 5}}) == 15
    assert _tokens({"usage": {"input_tokens": True, "output_tokens": 5}}) == 0
