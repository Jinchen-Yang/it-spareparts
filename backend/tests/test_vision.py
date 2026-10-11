"""视觉适配层契约测试：仅使用 MockTransport，不访问真实模型。"""

import asyncio
import base64
import json
import threading
from io import BytesIO
from time import monotonic

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from app.config import Settings
from app.services import vision as vision_module
from app.services.image_processing import ImageValidationError
from app.services.vision import (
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
    output = BytesIO()
    with Image.new("RGBA", (36, 18), (0, 0, 0, 0)) as image:
        image.save(output, format="PNG")
    return output.getvalue()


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
        if provider == "glm":
            assert not image_url.startswith("data:")
            assert "response_format" not in payload
            assert payload["thinking"] == {"type": "disabled"}
            encoded = image_url
        else:
            assert payload["response_format"] == {"type": "json_object"}
            assert image_url.startswith("data:image/jpeg;base64,")
            encoded = image_url.split(",", 1)[1]
            if provider == "qwen":
                assert payload["enable_thinking"] is False
        with Image.open(BytesIO(base64.b64decode(encoded, validate=True))) as image:
            assert image.format == "JPEG"
            assert image.size == (36, 18)
            assert image.getpixel((10, 10)) == (255, 255, 255)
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


@pytest.mark.parametrize("status", [301, 302, 307, 400, 401, 403, 404, 429, 500, 503])
def test_http_failure_does_not_follow_redirect_or_echo_body(settings, png, status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=SECRET, headers={"location": PRIVATE_URL})

    with pytest.raises(VisionUnavailable) as error:
        call(settings, png, handler)
    assert_safe(error.value)
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("exception", "expected"),
    [(httpx.ConnectError, VisionUnavailable), (httpx.ReadTimeout, VisionTimeout)],
)
def test_transport_errors_are_sanitized(settings, png, exception, expected):
    def handler(request):
        raise exception(PRIVATE_URL, request=request)

    with pytest.raises(expected) as error:
        call(settings, png, handler)
    assert_safe(error.value)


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

    with pytest.raises(ImageValidationError):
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


def test_cancelled_image_preparation_keeps_slot_until_thread_finishes(settings, png, monkeypatch):
    started = threading.Event()
    finish = threading.Event()

    def prepare(data, mime):
        started.set()
        if not finish.wait(timeout=3):
            raise AssertionError("测试必须释放图片线程")
        return b"jpeg"

    monkeypatch.setattr(vision_module, "prepare_vision_image", prepare)

    async def run():
        def unexpected(_):
            pytest.fail("取消解码后不得发送图片")

        async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as client:
            adapter = create_vision(settings, client=client)
            task = asyncio.create_task(adapter.recognize_pn(png, "image/png"))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                task.cancel()
                await asyncio.sleep(0)
                assert vision_module._VISION_SLOTS.acquire(blocking=False)
                assert not vision_module._VISION_SLOTS.acquire(blocking=False)
                vision_module._VISION_SLOTS.release()
            finally:
                finish.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert vision_module._VISION_SLOTS.acquire(blocking=False)
            assert vision_module._VISION_SLOTS.acquire(blocking=False)
            vision_module._VISION_SLOTS.release()
            vision_module._VISION_SLOTS.release()

    asyncio.run(run())
