"""提供商协议录制，网络关闭时也验证请求结构与可信来源边界。"""

import asyncio
import json

import httpx
import pytest

from app.agents.adapters import HTTPResearch, _tokens
from app.agents.contracts import Evidence, ResearchError
from app.config import Settings

SOURCE = "https://example.com/pn-123456"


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
        assert "PN-123456" in tool["search_query"]
        return reply(
            completion(
                "https://fabricated.example/",
                web_search=[{"title": "产品", "link": SOURCE, "content": "规格"}],
            )
        )

    result = asyncio.run(
        HTTPResearch(settings(), transport=httpx.MockTransport(handler)).search("PN-123456")
    )
    assert [str(item.url) for item in result.evidence] == [SOURCE]
    assert result.tokens == 17


def test_text_request_separates_model_specs_from_item_promises_and_pcie_ports():
    def handler(request):
        body = json.loads(request.content)
        prompt = body["messages"][0]["content"]
        assert "不能证明本件实物的真伪、成色或检测结果" in prompt
        assert "不能写入四个好坏件文案字段" in prompt
        assert "两个档位采用同一份中性商品文案" in prompt
        assert "细节详聊。" in prompt
        assert "good_* 标注好件" not in prompt
        assert "PCIe x4 中的 x4 表示通道数" in prompt
        assert "4x PCI-Express 之类原文不得直接推断 4 端口，需核实原文含义" in prompt
        assert "没有明确端口数量依据就不写" in prompt
        return reply(completion('{"fields":[],"images":[]}'))

    adapter = HTTPResearch(settings(), transport=httpx.MockTransport(handler))
    result = asyncio.run(adapter.analyze("436010", [Evidence(title="436010", url=SOURCE)]))
    assert result.fields == []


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
    result = asyncio.run(adapter.search("PN-123456"))
    assert result.evidence[0].snippet == ""
    assert result.tokens == 9


def test_search_query_includes_full_identity_and_product_context_without_marketplace_noise():
    def handler(request):
        query = json.loads(request.content)["messages"][0]["content"]
        assert '"DEMO-123456-R2"' in query
        assert "DDR4" in query and "Samsung" in query
        assert "闲鱼" not in query
        return reply(
            completion(
                web_search=[
                    {"title": "Samsung DEMO-123456-R2 DDR4", "link": SOURCE, "content": "资料"}
                ]
            )
        )

    adapter = HTTPResearch(settings(), transport=httpx.MockTransport(handler)).with_context(
        {"fields": {"manufacturer": "Samsung", "summary": "DDR4 16GB 内存"}}
    )
    assert len(asyncio.run(adapter.search("DEMO-123456-R2")).evidence) == 1


def test_qwen_model_answer_does_not_make_unrelated_source_relevant():
    data = {
        "output": {
            **completion("PN-123456 是目标产品"),
            "search_info": {
                "search_results": [{"url": "https://unrelated.example/", "title": "首页"}]
            },
        }
    }
    adapter = HTTPResearch(
        settings(search_model_provider="qwen", search_model_name="qwen-plus"),
        transport=httpx.MockTransport(lambda request: reply(data)),
    )
    assert asyncio.run(adapter.search("PN-123456")).evidence == []


ANTHROPIC_SEARCH = {
    "type": "message",
    "role": "assistant",
    "model": "glm-5.3-flash",
    "stop_reason": "end_turn",
    "content": [
        {"type": "thinking", "thinking": "先搜索。", "signature": "s"},
        {
            "type": "server_tool_use",
            "id": "call-1",
            "name": "web_search_prime",
            "input": {"location": "cn", "search_query": "PN-123456"},
        },
        {
            "type": "tool_result",
            "tool_use_id": "call-1",
            "content": (
                "[{'text': [{'title': '产品', 'link': '" + SOURCE + "', "
                "'content': '规格', 'refer': 'ref_1'}]}]"
            ),
        },
        {"type": "text", "text": "PN-123456 是某厂商的产品。来源：产品"},
    ],
    "usage": {"input_tokens": 100, "output_tokens": 50},
}


ANTHROPIC_SEARCH_HYBRID = {
    "type": "message",
    "role": "assistant",
    "model": "glm-5.3-flash",
    "stop_reason": "end_turn",
    "content": [
        {
            "type": "tool_result",
            "tool_use_id": "call-1",
            # 实测形状：引号单双混杂、末条 content 截断，无法整体按 JSON/字面量解析。
            "content": (
                "[{'text': [{'title': '产品页', 'link': '" + SOURCE + "', "
                "'content': '规格说明', 'refer': 'ref_1'}, "
                '{"title": "资料页", "link": "https://example.com/pn-123456/specs", '
                '"content": "被截断的长摘要1000\xa0...'
            ),
        },
    ],
    "usage": {"input_tokens": 90, "output_tokens": 40},
}


def test_glm_anthropic_search_tolerates_hybrid_quotes_and_truncation():
    result = asyncio.run(
        HTTPResearch(
            settings(search_model_base_url="https://open.bigmodel.cn/api/anthropic"),
            transport=httpx.MockTransport(lambda request: reply(ANTHROPIC_SEARCH_HYBRID)),
        ).search("PN-123456")
    )
    assert [str(item.url) for item in result.evidence] == [
        SOURCE,
        "https://example.com/pn-123456/specs",
    ]
    assert result.evidence[0].snippet == "规格说明"
    assert result.evidence[1].snippet == ""
    assert result.tokens == 130


def test_glm_anthropic_search_uses_server_tool_and_parses_literal_sources():
    def handler(request):
        assert str(request.url) == "https://open.bigmodel.cn/api/anthropic/v1/messages"
        assert request.headers["x-api-key"] == "search-secret"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["tools"] == [
            {"type": "web_search_20250305", "name": "web_search", "max_uses": 2}
        ]
        assert "PN-123456" in body["messages"][0]["content"]
        return reply(ANTHROPIC_SEARCH)

    result = asyncio.run(
        HTTPResearch(
            settings(
                search_model_name="glm-5.3-flash",
                search_model_base_url="https://open.bigmodel.cn/api/anthropic",
            ),
            transport=httpx.MockTransport(handler),
        ).search("PN-123456")
    )
    assert [str(item.url) for item in result.evidence] == [SOURCE]
    assert result.evidence[0].snippet == "规格"
    assert result.provider == "glm" and result.model == "glm-5.3-flash"
    assert result.tokens == 150


# 真实 DeepSeek Messages 搜索响应形状；商品与域名均替换为脱敏夹具。
DEEPSEEK_SEARCH = {
    "type": "message",
    "role": "assistant",
    "stop_reason": "end_turn",
    "content": [
        {
            "type": "server_tool_use",
            "id": "call-1",
            "name": "web_search",
            "input": {"query": "PN-123456-R2"},
        },
        {
            "type": "web_search_tool_result",
            "tool_use_id": "call-1",
            "content": [
                {
                    "type": "web_search_result",
                    "title": "PN-123456-R2 4GB DDR3 RDIMM",
                    "url": "https://example.com/products/item-42?ref=source#details",
                    "encrypted_content": "opaque-provider-data",
                    "page_age": None,
                },
                {
                    "type": "web_search_result",
                    "title": "PN-123456-R2 store homepage",
                    "url": "https://store.example/",
                    "encrypted_content": "opaque",
                },
                {
                    "type": "web_search_result",
                    "title": "PN-123456-R1",
                    "url": "https://store.example/other-suffix",
                },
            ],
        },
        {
            "type": "text",
            "text": "Invented https://fake.example/PN-123456-R2",
            "citations": [
                {
                    "url": "https://example.com/products/item-42?ref=source#details",
                    "cited_text": "4GB DDR3 ECC Registered",
                },
                {"url": "https://fake.example/PN-123456-R2", "cited_text": "unsupported"},
            ],
        },
    ],
    "usage": {
        "input_tokens": 100,
        "output_tokens": 50,
        "server_tool_use": {"web_search_requests": 1},
    },
}


@pytest.mark.parametrize(
    "base",
    [
        "",
        "https://api.deepseek.com",
        "https://api.deepseek.com/anthropic",
        "https://api.deepseek.com/anthropic/v1",
    ],
)
def test_deepseek_native_search_keeps_structured_full_urls_and_real_excerpts(base):
    def handler(request):
        assert str(request.url) == "https://api.deepseek.com/anthropic/v1/messages"
        assert request.headers["x-api-key"] == "search-secret"
        body = json.loads(request.content)
        assert body["model"] == "deepseek-flash"
        assert body["output_config"] == {"effort": "low"}
        assert body["tools"] == [
            {"type": "web_search_20250305", "name": "web_search", "max_uses": 2}
        ]
        return reply(DEEPSEEK_SEARCH)

    result = asyncio.run(
        HTTPResearch(
            settings(
                search_model_provider="deepseek",
                search_model_name="deepseek-flash",
                search_model_base_url=base,
            ),
            transport=httpx.MockTransport(handler),
        ).search("PN-123456-R2")
    )
    assert [str(item.url) for item in result.evidence] == [
        "https://example.com/products/item-42?ref=source#details"
    ]
    assert result.evidence[0].snippet == "4GB DDR3 ECC Registered"
    assert {item.reason for item in result.rejected_evidence} == {
        "homepage_or_listing",
        "pn_not_matched",
    }
    assert result.provider == "deepseek" and result.tokens == 150


@pytest.mark.parametrize("provider", ["deepseek", "glm", "qwen"])
def test_rejected_replacement_source_does_not_discard_valid_product_evidence(provider):
    rows = [
        {"title": "PN-123456-R2 memory", "url": SOURCE},
        {"title": "Other-brand replacement for PN-123456-R2", "url": SOURCE + "/replacement"},
    ]
    if provider == "deepseek":
        data = {
            **DEEPSEEK_SEARCH,
            "content": [
                {
                    "type": "web_search_tool_result",
                    "content": [{"type": "web_search_result", **row} for row in rows],
                }
            ],
        }
    elif provider == "qwen":
        data = {"output": {**completion(), "search_info": {"search_results": rows}}}
    else:
        data = completion(web_search=[{"title": row["title"], "link": row["url"]} for row in rows])
    adapter = HTTPResearch(
        settings(search_model_provider=provider),
        transport=httpx.MockTransport(lambda request: reply(data)),
    )
    result = asyncio.run(adapter.search("PN-123456-R2"))
    assert [str(entry.url) for entry in result.evidence] == [SOURCE]
    assert result.rejected_evidence[0].reason == "compatibility_reference"
    assert result.model_dump(mode="json")["rejected_evidence"][0]["url"] == SOURCE + "/replacement"


@pytest.mark.parametrize(
    "content",
    [
        [{"type": "text", "text": "https://example.com/PN-123456-R2"}],
        [
            {
                "type": "web_search_tool_result",
                "content": {"type": "web_search_tool_result_error", "error_code": "unavailable"},
            }
        ],
        [{"type": "web_search_tool_result", "content": []}],
    ],
)
def test_deepseek_rejects_missing_or_failed_structured_search_results(content):
    data = {**DEEPSEEK_SEARCH, "content": content}
    adapter = HTTPResearch(
        settings(search_model_provider="deepseek"),
        transport=httpx.MockTransport(lambda request: reply(data)),
    )
    with pytest.raises(ResearchError, match="可验证的来源结构"):
        asyncio.run(adapter.search("PN-123456-R2"))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.update(stop_reason="max_tokens"),
        lambda data: data["content"].pop(2),
        lambda data: data["content"][2].update(content="解析不了的乱码"),
        lambda data: data["content"][2].update(
            content=json.dumps([{"text": [{"title": "无链接", "content": "x"}]}])
        ),
    ],
)
def test_glm_anthropic_search_rejects_truncated_or_sourceless(mutate):
    data = json.loads(json.dumps(ANTHROPIC_SEARCH))
    mutate(data)
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(search_model_base_url="https://open.bigmodel.cn/api/anthropic"),
                transport=httpx.MockTransport(lambda request: reply(data)),
            ).search("PN-123456")
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"search_model_provider": "unsupported"},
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
                "PN-123456"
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
            "PN-123456", [Evidence(title="资料", url=SOURCE)]
        )
    )
    assert result.provider == "deepseek" and result.fields[0].field == "brand"


@pytest.mark.parametrize("invalid_images", [None, {}, [{"confidence": "high"}], [{}] * 21])
def test_invalid_image_structure_keeps_strictly_valid_text_with_diagnostics(invalid_images):
    payload = {
        "fields": [
            {
                "field": "good_title",
                "value": "有来源的风扇好件",
                "confidence": 0.95,
                "source_urls": [SOURCE],
            }
        ],
        "images": invalid_images,
    }
    adapter = HTTPResearch(
        settings(),
        transport=httpx.MockTransport(lambda request: reply(completion(json.dumps(payload)))),
    )
    result = asyncio.run(adapter.analyze("PN-123456", [Evidence(title="资料", url=SOURCE)]))
    assert result.fields[0].value == "有来源的风扇好件"
    assert not result.images and len(result.image_validation_errors) == 1
    issue = result.image_validation_errors[0]
    if isinstance(invalid_images, list) and len(invalid_images) == 1:
        assert issue.index == 0 and issue.reason == "invalid_candidate"
        assert "float_type" in issue.error_types
    else:
        assert issue.index is None and issue.reason == "invalid_collection"


def test_invalid_image_does_not_discard_other_valid_images_or_leak_raw_values():
    valid = {
        "url": "https://example.com/product.jpg",
        "source_url": SOURCE,
        "confidence": 0.9,
    }
    payload = {
        "fields": [],
        "images": [{**valid, "confidence": "private-invalid-value"}, valid],
    }
    result = asyncio.run(
        HTTPResearch(
            settings(),
            transport=httpx.MockTransport(lambda request: reply(completion(json.dumps(payload)))),
        ).analyze("PN-123456", [])
    )
    assert len(result.images) == 1 and result.images[0].confidence == 0.9
    assert result.image_validation_errors[0].index == 0
    assert "private-invalid-value" not in result.model_dump_json()


@pytest.mark.parametrize(
    "payload",
    [
        {
            "fields": [{"field": "good_title", "value": "标题", "confidence": "high"}],
            "images": [{}],
        },
        {"fields": [], "images": [], "image_validation_errors": []},
        {"fields": [], "images": [], "untrusted": "extra"},
    ],
)
def test_image_isolation_does_not_relax_text_or_top_level_contract(payload):
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(),
                transport=httpx.MockTransport(
                    lambda request: reply(completion(json.dumps(payload)))
                ),
            ).analyze("PN-123456", [])
        )


def test_text_validation_failure_records_type_without_model_input():
    payload = {
        "fields": [{"field": "good_title", "value": "标题", "confidence": "private-invalid-value"}],
        "images": [],
    }
    with pytest.raises(ResearchError) as raised:
        asyncio.run(
            HTTPResearch(
                settings(),
                transport=httpx.MockTransport(
                    lambda request: reply(completion(json.dumps(payload)))
                ),
            ).analyze("PN-123456", [])
        )
    assert "float_type" in str(raised.value)
    assert "private-invalid-value" not in str(raised.value)


def test_truncated_text_envelope_is_not_salvaged_as_partial_image_result():
    data = completion('{"fields":[],"images":[]}')
    data["choices"][0]["finish_reason"] = "length"
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(), transport=httpx.MockTransport(lambda request: reply(data))
            ).analyze("PN-123456", [])
        )


def test_glm_53_text_limits_default_thinking_without_unsupported_disable():
    def handler(request):
        body = json.loads(request.content)
        assert body["reasoning_effort"] == "low"
        assert body["max_tokens"] == 4096
        assert "thinking" not in body
        return reply(completion('{"fields":[],"images":[]}'))

    asyncio.run(
        HTTPResearch(
            settings(text_model_provider="glm", text_model_name="glm-5.3-flash"),
            transport=httpx.MockTransport(handler),
        ).analyze("PN-123456", [])
    )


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
            ).analyze("PN-123456", [])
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
                    "PN-123456"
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
            ).search("PN-123456")
        )
    truncated = completion()
    truncated["choices"][0]["finish_reason"] = "length"
    with pytest.raises(ResearchError):
        asyncio.run(
            HTTPResearch(
                settings(), transport=httpx.MockTransport(lambda r: reply(truncated))
            ).search("PN-123456")
        )


def test_native_usage_without_total_preserves_reported_input_and_output():
    assert _tokens({"usage": {"input_tokens": 10, "output_tokens": 5}}) == 15
    assert _tokens({"usage": {"input_tokens": True, "output_tokens": 5}}) == 0
