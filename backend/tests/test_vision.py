"""视觉适配层契约测试：仅使用 MockTransport，不访问真实模型。"""

import asyncio
import json
import logging
import threading
from time import monotonic

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import vision as vision_module
from app.services.vision import (
    VisionAuthenticationFailed,
    VisionBalanceInsufficient,
    VisionBusy,
    VisionCandidate,
    VisionInvalidResponse,
    VisionNotConfigured,
    VisionTimeout,
    VisionUnavailable,
    create_vision,
)

SECRET = "offline-api-secret-must-never-be-public"
PRIVATE_URL = f"https://model.invalid/chat/completions?key={SECRET}"


@pytest.fixture
def settings():
    return Settings(
        vision_model_provider="glm",
        vision_model_name="glm-4.6v",
        vision_model_api_key=SECRET,
        vision_model_base_url="https://model.invalid/v4",
    )


@pytest.fixture
def png():
    return "https://private-bucket.oss.invalid/recognition/label.jpg?x-oss-signature=short-lived"


@pytest.fixture(autouse=True)
def isolated_slots(monkeypatch):
    monkeypatch.setattr(vision_module, "_VISION_SLOTS", threading.BoundedSemaphore(2))


def envelope(content=None, *, finish_reason="stop", **extra):
    if content is None:
        content = json.dumps({"candidates": [{"pn": "ABC-123", "confidence": 0.9}]})
    return {
        "id": "offline-request-id",
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        **extra,
    }


def call(settings, png, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await create_vision(settings, client=client).recognize_pn(png, "image/png")

    return asyncio.run(run())


def assert_safe(error):
    assert SECRET not in str(error)
    assert PRIVATE_URL not in str(error)
    assert error.__cause__ is None


@pytest.mark.parametrize(
    ("provider", "model"),
    [("glm", "glm-4.6v"), ("deepseek", "deepseek-flash"), ("qwen", "qwen3-vl-plus")],
)
def test_provider_payload_and_decoded_candidate_contract(settings, png, provider, model):
    observed = []
    original = png[:]

    def handler(request):
        observed.append(request)
        assert str(request.url) == "https://model.invalid/v4/chat/completions"
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["accept-encoding"] == "identity"
        payload = json.loads(request.content)
        assert payload["model"] == model
        assert payload["stream"] is False
        assert payload["max_tokens"] == 4096
        content = payload["messages"][0]["content"]
        assert payload["messages"][0]["role"] == "user"
        assert "JSON" in content[0]["text"]
        image_url = content[1]["image_url"]["url"]
        assert image_url == png
        assert not image_url.startswith("data:")
        if provider == "glm":
            assert "response_format" not in payload
            assert payload["thinking"] == {"type": "disabled"}
        else:
            assert payload["response_format"] == {"type": "json_object"}
            if provider == "qwen":
                assert payload["enable_thinking"] is False
            elif provider == "deepseek":
                assert payload["thinking"] == {"type": "disabled"}
        content = json.dumps({"candidates": [{"pn": " ABC-123 ", "confidence": 1}]})
        return httpx.Response(200, json=envelope(content))

    configured = settings.model_copy(
        update={"vision_model_provider": provider, "vision_model_name": model}
    )
    result = call(configured, png, handler)
    assert result.candidates == [VisionCandidate("ABC-123", 1.0)]
    assert (result.provider, result.model, result.request_id) == (
        provider,
        model,
        "offline-request-id",
    )
    assert result.usage == {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    assert len(observed) == 1
    assert png == original


def test_empty_candidate_array_is_valid_recognition_result(settings, png):
    result = call(settings, png, lambda _: httpx.Response(200, json=envelope('{"candidates":[]}')))
    assert result.candidates == []


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   ",
        "not json",
        '```json\n{"candidates":[]}\n```',
        '{"candidates":[],"candidates":[]}',
        '{"candidates":[{"pn":"A","pn":"B","confidence":0.8}]}',
        '{"candidates":[{"pn":"A","confidence":NaN}]}',
        '{"candidates":[{"pn":"A","confidence":Infinity}]}',
        '{"candidates":[{"pn":"A","confidence":1e9999}]}',
        json.dumps({"candidates": [{"pn": "A", "confidence": -0.1}]}),
        json.dumps({"candidates": [{"pn": "A", "confidence": 1.1}]}),
        json.dumps({"candidates": [{"pn": "A", "confidence": True}]}),
        json.dumps({"candidates": [{"pn": "A", "confidence": "0.8"}]}),
        json.dumps({"candidates": [{"pn": 123, "confidence": 0.8}]}),
        json.dumps({"candidates": [{"pn": " ", "confidence": 0.8}]}),
        json.dumps({"candidates": [{"pn": "A" * 257, "confidence": 0.8}]}),
        json.dumps({"candidates": [{"pn": "A", "confidence": 0.8, "secret": SECRET}]}),
        json.dumps({"candidates": [{"pn": "A", "confidence": 0.8}] * 11}),
        json.dumps({"candidates": [], "secret": SECRET}),
        json.dumps({"candidates": None}),
        json.dumps({"candidates": "A"}),
        json.dumps({"candidates": [{}]}),
        json.dumps([]),
        json.dumps(None),
        "[" * 1200 + "]" * 1200,
    ],
)
def test_invalid_model_json_is_sanitized_and_not_retried(settings, png, content):
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(200, json=envelope(content))

    with pytest.raises(VisionInvalidResponse) as error:
        call(settings, png, handler)
    assert_safe(error.value)
    assert len(observed) == 1


@pytest.mark.parametrize("finish_reason", ["length", "sensitive", "tool_calls", None])
def test_truncated_refused_or_incomplete_answer_is_not_treated_as_success(
    settings, png, finish_reason
):
    with pytest.raises(VisionInvalidResponse):
        call(
            settings, png, lambda _: httpx.Response(200, json=envelope(finish_reason=finish_reason))
        )


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"finish_reason": "stop", "message": None}]},
        {"choices": [{"finish_reason": "stop", "message": {"role": "user", "content": "{}"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": []}}]},
    ],
)
def test_malformed_envelope(settings, png, body):
    with pytest.raises(VisionInvalidResponse):
        call(settings, png, lambda _: httpx.Response(200, json=body))


def test_metadata_is_optional_and_bounded(settings, png):
    body = envelope(
        id="x" * 257, usage={"prompt_tokens": True, "total_tokens": -1, "extra": SECRET}
    )
    result = call(settings, png, lambda _: httpx.Response(200, json=body))
    assert result.request_id is None
    assert result.usage == {}
    assert SECRET not in repr(result)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("vision_model_provider", ""),
        ("vision_model_provider", "unsupported-provider"),
        ("vision_model_name", ""),
        ("vision_model_name", "\ud800"),
        ("vision_model_api_key", ""),
        ("vision_model_api_key", "密钥示例"),
        ("vision_model_api_key", "secret\r\ninjected-header"),
        ("vision_model_base_url", ""),
        ("vision_model_base_url", "http://model.invalid/v4"),
        ("vision_model_base_url", f"https://user:{SECRET}@model.invalid/v4"),
        ("vision_model_base_url", f"https://model.invalid/v4?key={SECRET}"),
        ("vision_model_base_url", "https://model.invalid/#fragment"),
        ("vision_model_base_url", "https://model.invalid:999999/v4"),
        ("vision_model_base_url", "https://[bad/v4"),
        ("vision_model_base_url", "https://bad host/v4"),
        ("vision_model_base_url", "https://bad\\host/v4"),
        ("vision_model_base_url", "https://model.invalid/\nv4"),
        ("vision_model_base_url", "https:///missing-host"),
    ],
)
def test_configuration_failure_is_lazy_and_never_calls_model(settings, png, field, value):
    fields = settings.model_dump()
    fields[field] = value
    configured = Settings(**fields)
    adapter = create_vision(configured)
    assert adapter is not None

    def unexpected(_):
        pytest.fail("错误配置不得调用模型")

    with pytest.raises(VisionNotConfigured) as error:
        call(configured, png, unexpected)
    assert_safe(error.value)


@pytest.mark.parametrize("timeout", [0, 0.5, 46, float("nan"), float("inf")])
def test_model_timeout_must_be_between_one_and_45_seconds(timeout):
    with pytest.raises(ValidationError):
        Settings(vision_model_timeout_seconds=timeout)


@pytest.mark.parametrize(
    ("status", "expected", "reason"),
    [
        (301, VisionUnavailable, "upstream_http_error"),
        (302, VisionUnavailable, "upstream_http_error"),
        (307, VisionUnavailable, "upstream_http_error"),
        (400, VisionUnavailable, "upstream_http_error"),
        (401, VisionAuthenticationFailed, "authentication"),
        (402, VisionBalanceInsufficient, "payment_required"),
        (403, VisionAuthenticationFailed, "authentication"),
        (404, VisionUnavailable, "upstream_http_error"),
        (429, VisionBusy, "rate_limited"),
        (500, VisionUnavailable, "upstream_http_error"),
        (501, VisionUnavailable, "upstream_http_error"),
        (502, VisionUnavailable, "upstream_http_error"),
        (503, VisionUnavailable, "upstream_http_error"),
        (504, VisionUnavailable, "upstream_http_error"),
        (505, VisionUnavailable, "upstream_http_error"),
    ],
)
def test_http_failure_has_bounded_retry_and_never_follows_redirect_or_echoes_body(
    settings, png, status, expected, reason, caplog
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=SECRET, headers={"location": PRIVATE_URL})

    # 模型名也视为未消毒配置，不得被日志拼接输出。
    configured = settings.model_copy(update={"vision_model_name": SECRET + "\nforged-log"})
    with pytest.raises(expected) as error:
        call(configured, png, handler)
    assert_safe(error.value)
    attempts = 2 if status in {429, 500, 502, 503, 504} else 1
    assert len(requests) == attempts
    records = [r for r in caplog.records if r.name == "app.services.vision"]
    assert len(records) == attempts
    for attempt, record in enumerate(records, 1):
        assert record.args[:3] == ("glm", status, reason)
        assert isinstance(record.args[3], int) and record.args[3] >= 0
        assert record.args[4] == attempt
        assert record.exc_info is None
    assert SECRET not in caplog.text and png not in caplog.text
    assert "forged-log" not in caplog.text and PRIVATE_URL not in caplog.text


@pytest.mark.parametrize("status, expected", [(429, VisionBusy), (503, VisionUnavailable)])
@pytest.mark.parametrize("retry_after", ["30", "Wed, 21 Oct 2037 07:28:00 GMT", "invalid"])
def test_retry_after_response_is_not_retried_early(settings, png, status, expected, retry_after):
    calls = 0

    def handler(_):
        nonlocal calls
        calls += 1
        return httpx.Response(status, headers={"retry-after": retry_after})

    with pytest.raises(expected):
        call(settings, png, handler)
    assert calls == 1


@pytest.mark.parametrize(
    "body",
    [envelope(finish_reason="length"), envelope(""), envelope(SECRET)],
)
def test_invalid_response_log_is_fixed_and_contains_no_model_text(settings, png, body, caplog):
    with pytest.raises(VisionInvalidResponse):
        call(settings, png, lambda _: httpx.Response(200, json=body))
    records = [r for r in caplog.records if r.name == "app.services.vision"]
    assert len(records) == 1
    assert records[0].args[:3] == ("glm", 200, "invalid_response")
    assert records[0].exc_info is None
    assert SECRET not in caplog.text and png not in caplog.text


@pytest.mark.parametrize(
    ("exception", "expected"),
    [(httpx.ConnectError, VisionUnavailable), (httpx.ReadTimeout, VisionTimeout)],
)
def test_transport_errors_are_sanitized(settings, png, exception, expected, caplog):
    def handler(request):
        raise exception(PRIVATE_URL, request=request)

    with pytest.raises(expected) as error:
        call(settings, png, handler)
    assert_safe(error.value)
    records = [r for r in caplog.records if r.name == "app.services.vision"]
    assert len(records) == (1 if expected is VisionTimeout else 2)
    assert records[0].args[:3] == (
        "glm", "none", "timeout" if expected is VisionTimeout else "transport_error"
    )
    assert SECRET not in caplog.text and PRIVATE_URL not in caplog.text


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks, *, delay=0):
        self.chunks = chunks
        self.delay = delay
        self.reads = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("status", [400, 401, 402, 403, 429, 503])
def test_http_failure_is_classified_without_reading_response_body(settings, png, status):
    stream = Stream([SECRET.encode()] * 100)
    expected = {
        401: VisionAuthenticationFailed,
        403: VisionAuthenticationFailed,
        402: VisionBalanceInsufficient,
        429: VisionBusy,
    }.get(status, VisionUnavailable)
    with pytest.raises(expected):
        call(settings, png, lambda _: httpx.Response(status, stream=stream))
    assert stream.reads == 0
    assert stream.closed
    # 一次失败不能占住模型槽，下一次同票据识别仍可调用。
    assert call(settings, png, lambda _: httpx.Response(200, json=envelope())).candidates


@pytest.mark.parametrize(
    "failure", [429, 500, 503, httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError]
)
def test_transient_failure_retries_once_using_the_same_photo(settings, png, failure):
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            if isinstance(failure, int):
                return httpx.Response(failure, text=SECRET)
            raise failure(PRIVATE_URL, request=request)
        return httpx.Response(200, json=envelope())

    result = call(settings, png, handler)
    assert result.candidates == [VisionCandidate("ABC-123", 0.9)]
    assert len(requests) == 2
    assert requests[0].content == requests[1].content


@pytest.mark.parametrize(
    "error_type", [httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError]
)
def test_persistent_transient_transport_failure_stops_after_two_attempts(
    settings, png, error_type
):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise error_type(PRIVATE_URL, request=request)

    with pytest.raises(VisionUnavailable):
        call(settings, png, handler)
    assert calls == 2
    assert call(settings, png, lambda _: httpx.Response(200, json=envelope())).candidates


def test_retry_and_response_stream_share_one_total_deadline(settings, png, monkeypatch):
    monkeypatch.setattr(vision_module, "_RETRY_DELAY_SECONDS", 0.01)
    fast = settings.model_copy(update={"vision_model_timeout_seconds": 0.07})
    encoded = json.dumps(envelope()).encode()
    stream = Stream([encoded[:20], encoded[20:40], encoded[40:]], delay=0.02)
    calls = 0

    async def handler(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(0.025)
            return httpx.Response(503)
        return httpx.Response(200, stream=stream)

    before = monotonic()
    with pytest.raises(VisionTimeout):
        call(fast, png, handler)
    assert monotonic() - before < 0.3
    assert calls == 2
    assert 0 < stream.reads < 3
    assert stream.closed
    assert call(settings, png, lambda _: httpx.Response(200, json=envelope())).candidates


def test_backoff_holds_bounded_slots_and_cancellation_releases_them(settings, png, monkeypatch):
    monkeypatch.setattr(vision_module, "_RETRY_DELAY_SECONDS", 60)

    async def run():
        entered = asyncio.Event()
        requests = []

        async def handler(request):
            requests.append(request)
            if len(requests) == 2:
                entered.set()
            return httpx.Response(503)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = create_vision(settings, client=client)
            tasks = [asyncio.create_task(adapter.recognize_pn(png, "image/png")) for _ in range(2)]
            try:
                await asyncio.wait_for(entered.wait(), 2)
                with pytest.raises(VisionBusy):
                    await adapter.recognize_pn(png, "image/png")
                assert len(requests) == 2
            finally:
                for task in tasks:
                    task.cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(result, asyncio.CancelledError) for result in results)
        assert vision_module._VISION_SLOTS.acquire(blocking=False)
        assert vision_module._VISION_SLOTS.acquire(blocking=False)
        vision_module._VISION_SLOTS.release()
        vision_module._VISION_SLOTS.release()

    asyncio.run(run())


@pytest.mark.parametrize("length", [None, "1", "999999", "invalid", "-1"])
def test_response_limit_stops_stream_and_closes_response(settings, png, length):
    stream = Stream([b"x" * (256 * 1024), b"x", SECRET.encode()])
    headers = {} if length is None else {"content-length": length}
    with pytest.raises(VisionInvalidResponse):
        call(settings, png, lambda _: httpx.Response(200, stream=stream, headers=headers))
    assert stream.closed
    assert stream.reads <= 2
    if length in {"999999", "invalid", "-1"}:
        assert stream.reads == 0


def test_compressed_response_is_rejected_before_decompression(settings, png):
    stream = Stream([b"compressed-content"])
    with pytest.raises(VisionInvalidResponse):
        call(
            settings,
            png,
            lambda _: httpx.Response(200, stream=stream, headers={"content-encoding": "gzip"}),
        )
    assert stream.closed
    assert stream.reads == 0


def test_deadline_stops_slow_complete_response_even_when_each_chunk_arrives(settings, png):
    # 缩短测试时钟；生产 Settings 的允许区间另有校验测试。
    fast = settings.model_copy(update={"vision_model_timeout_seconds": 0.04})
    stream = Stream([b"x"] * 100, delay=0.01)
    before = monotonic()
    with pytest.raises(VisionTimeout) as error:
        call(fast, png, lambda _: httpx.Response(200, stream=stream))
    assert_safe(error.value)
    assert monotonic() - before < 2
    assert stream.closed
    assert stream.reads < 100


def test_invalid_source_image_never_calls_model_and_returns_slot(settings):
    def handler(_):
        pytest.fail("损坏图片不得调用模型")

    with pytest.raises(VisionInvalidResponse):
        call(settings, b"not an image", handler)
    assert vision_module._VISION_SLOTS.acquire(blocking=False)
    assert vision_module._VISION_SLOTS.acquire(blocking=False)
    vision_module._VISION_SLOTS.release()
    vision_module._VISION_SLOTS.release()


def test_two_concurrent_calls_reject_third_and_release_after_cancellation(settings, png):
    async def run():
        both_started = asyncio.Event()
        finish = asyncio.Event()
        requests = []

        async def handler(request):
            requests.append(request)
            if len(requests) == 2:
                both_started.set()
            await finish.wait()
            return httpx.Response(200, json=envelope())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # 两个实例也共享进程限制，防止绕过工厂反复创建实例。
            first = create_vision(settings, client=client)
            second = create_vision(settings, client=client)
            tasks = [
                asyncio.create_task(adapter.recognize_pn(png, "image/png"))
                for adapter in (first, second)
            ]
            await asyncio.wait_for(both_started.wait(), 2)
            with pytest.raises(VisionBusy):
                await first.recognize_pn(png, "image/png")
            tasks[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]
            replacement = asyncio.create_task(first.recognize_pn(png, "image/png"))
            finish.set()
            await asyncio.gather(tasks[1], replacement)
            assert len(requests) == 3
            assert not client.is_closed

    asyncio.run(run())


@pytest.mark.parametrize(
    "url",
    [
        "http://bucket.invalid/a.jpg",
        "data:image/png;base64,AAAA",
        "https://user:password@bucket.invalid/a.jpg",
        "https://bucket.invalid/a.jpg#secret",
        "https://bucket.invalid/a\n.jpg",
    ],
)
def test_non_https_or_embedded_credentials_image_url_is_rejected(settings, url):
    with pytest.raises(VisionInvalidResponse):
        call(settings, url, lambda _: pytest.fail("错误图片 URL 不得调用模型"))


def call_with_categories(settings, png, categories, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await create_vision(settings, client=client).recognize_pn(
                png, "image/png", categories=categories
            )

    return asyncio.run(run())


def categorized_body(category="硬盘", confidence=0.9):
    return json.dumps(
        {
            "item_category": category,
            "category_confidence": confidence,
            "candidates": [{"pn": "ABC-123", "confidence": 0.9}],
        }
    )


def test_category_prompt_carries_list_and_result_parses_category(settings, png):
    prompts = []

    def handler(request):
        prompts.append(json.loads(request.content)["messages"][0]["content"][0]["text"])
        return httpx.Response(200, json=envelope(categorized_body()))

    result = call_with_categories(settings, png, ("硬盘", "处理器"), handler)
    assert prompts[0] == vision_module._category_prompt(("硬盘", "处理器"))
    assert "硬盘、处理器" in prompts[0]
    assert "item_category" in prompts[0]
    assert result.item_category == "硬盘"
    assert result.category_confidence == 0.9
    assert result.candidates == [VisionCandidate("ABC-123", 0.9)]


def test_out_of_list_or_unknown_category_normalizes_to_unknown(settings, png):
    def handler(_):
        return httpx.Response(200, json=envelope(categorized_body("显卡输出模块")))

    result = call_with_categories(settings, png, ("硬盘", "处理器"), handler)
    assert result.item_category == vision_module._UNKNOWN_CATEGORY
    assert result.category_confidence == 0.9

    def unknown_handler(_):
        return httpx.Response(200, json=envelope(categorized_body("unknown", 0.4)))

    result = call_with_categories(settings, png, ("硬盘", "处理器"), unknown_handler)
    assert result.item_category == "unknown"
    assert result.category_confidence == 0.4


def test_missing_category_fields_degrade_to_none_not_failure(settings, png):
    body = json.dumps({"candidates": [{"pn": "ABC-123", "confidence": 0.9}]})

    def handler(_):
        return httpx.Response(200, json=envelope(body))

    result = call_with_categories(settings, png, ("硬盘",), handler)
    assert result.candidates == [VisionCandidate("ABC-123", 0.9)]
    assert result.item_category is None and result.category_confidence is None


@pytest.mark.parametrize(
    "payload",
    [
        {"item_category": "硬盘", "category_confidence": 1.5, "candidates": []},
        {"item_category": "硬盘", "category_confidence": "0.9", "candidates": []},
        {"item_category": "硬盘", "category_confidence": True, "candidates": []},
        {"item_category": "x" * 65, "category_confidence": 0.9, "candidates": []},
        {"item_category": "硬盘", "candidates": [], "extra": "field"},
        {"item_category": "硬盘", "category_confidence": 0.9, "candidates": None},
    ],
)
def test_invalid_category_payload_is_rejected(settings, png, payload):
    with pytest.raises(VisionInvalidResponse):
        call_with_categories(settings, png, ("硬盘",), lambda _: httpx.Response(
            200, json=envelope(json.dumps(payload))
        ))


def _deepseek_settings(settings, **updates):
    return settings.model_copy(
        update={
            "vision_model_provider": "deepseek",
            "vision_model_name": "deepseek-flash",
            "vision_model_base_url": "https://api.deepseek.com/v4",
            **updates,
        }
    )


def test_clean_categories_dedupes_bounds_and_caps():
    # 进入提示词的清洗：去重、剔除脏值与非字符串、超过 32 个截断。
    values = ["硬盘", "硬盘", " 处理器 ", "x" * 25, "坏\t值", "", None, 123]
    assert vision_module._clean_categories(values) == ("硬盘", "处理器")
    assert vision_module._clean_categories(
        tuple(f"品类{i:02d}" for i in range(40))
    ) == tuple(f"品类{i:02d}" for i in range(32))


def test_budget_truncates_category_tail_instead_of_failing(settings, png, caplog):
    caplog.set_level(logging.INFO, logger="app.services.vision")
    # 用与实现相同的估算函数确定“恰好放得下一个品类”的预算，保证确定性。
    categories = tuple(f"品类编号{i:02d}" for i in range(12))
    adapter = create_vision(_deepseek_settings(settings))
    provider, model, _key, endpoint = adapter._configuration()
    single = adapter._payload(
        provider, model, png, vision_module._category_prompt(categories[:1])
    )
    full = adapter._payload(provider, model, png, vision_module._category_prompt(categories))
    from app.agents.adapters import _estimated_input_tokens, _image_token_reserve

    reserve = _image_token_reserve(provider, model, endpoint, 16386)
    budget = _estimated_input_tokens(single, image_tokens=reserve) + single["max_tokens"]

    prompts = []

    def handler(request):
        prompts.append(json.loads(request.content)["messages"][0]["content"][0]["text"])
        return httpx.Response(200, json=envelope(categorized_body(categories[0])))

    configured = _deepseek_settings(settings, research_budget_tokens=budget)
    result = call_with_categories(configured, png, categories, handler)
    assert result.item_category == categories[0] and result.candidates
    assert categories[0] in prompts[0] and categories[1] not in prompts[0]
    assert "vision_category_list_truncated" in caplog.text


def test_exhausted_budget_falls_back_to_plain_prompt(settings, png, caplog):
    prompts = []

    def handler(request):
        prompts.append(json.loads(request.content)["messages"][0]["content"][0]["text"])
        return httpx.Response(200, json=envelope())

    configured = _deepseek_settings(settings, research_budget_tokens=1)
    result = call_with_categories(configured, png, ("硬盘", "处理器"), handler)
    assert result.candidates == [VisionCandidate("ABC-123", 0.9)]
    assert result.item_category is None
    assert prompts[0] == vision_module._PROMPT
    assert "vision_category_budget_exhausted" in caplog.text
