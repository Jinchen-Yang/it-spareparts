"""只对已解析的云端 busy 重试，超时/未知结果不重放。"""

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.services import cloud_images
from app.services.cloud_images import HTTPCloudImages, request_signature
from app.services.storage import StorageUnavailable

SECRET = "offline-cloud-busy-secret-32-characters"


def response(status, payload):
    return httpx.Response(status, stream=httpx.ByteStream(json.dumps(payload).encode()))


def client(transport, timeout=60):
    settings = Settings(cloud_images_url="https://cloud.invalid", cloud_images_secret=SECRET)
    settings.cloud_images_timeout_seconds = timeout
    return HTTPCloudImages(settings, transport=httpx.MockTransport(transport))


def test_busy_retries_backoff_with_same_request_and_refreshed_signature(monkeypatch, caplog):
    calls, delays = [], []
    clock = iter([1000, 1001, 1003])

    def transport(request):
        calls.append(request)
        return response(429, {"error": "busy"}) if len(calls) < 3 else response(200, {"ok": True})

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(cloud_images, "time", SimpleNamespace(time=lambda: next(clock)))
    monkeypatch.setattr(cloud_images.asyncio, "sleep", sleep)
    client(transport).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert delays == [0.5, 1.0]
    assert len({request.headers["x-cloud-request-id"] for request in calls}) == 1
    assert len({request.content for request in calls}) == 1
    assert [request.headers["x-cloud-timestamp"] for request in calls] == ["1000", "1001", "1003"]
    for request in calls:
        assert request.headers["x-cloud-signature"] == request_signature(
            SECRET,
            request.headers["x-cloud-timestamp"],
            request.headers["x-cloud-request-id"],
            request.content,
        )
    assert [record.getMessage() for record in caplog.records] == [
        f"云端图片处理失败 operation=thumbnail status=429 error=busy attempt={attempt}"
        for attempt in (1, 2)
    ]


def test_busy_stops_after_three_retries_without_exposing_response(monkeypatch):
    calls, delays = [], []

    def transport(request):
        calls.append(request)
        return response(429, {"error": "busy", "private": SECRET})

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(cloud_images.asyncio, "sleep", sleep)
    with pytest.raises(StorageUnavailable) as caught:
        client(transport).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 4 and delays == [0.5, 1.0, 2.0]
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "status,error",
    [(401, "busy"), (429, "rate_limited"), (503, "busy"), (504, "processing_timeout")],
)
def test_other_status_and_errors_are_not_retried(status, error):
    calls = []

    def transport(request):
        calls.append(request)
        return response(status, {"error": error})

    with pytest.raises(StorageUnavailable):
        client(transport).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 1


@pytest.mark.parametrize("payload", [b"not-json", b"[]", b"x" * (64 * 1024 + 1)])
def test_invalid_busy_response_is_not_retried(payload):
    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(429, stream=httpx.ByteStream(payload))

    with pytest.raises(StorageUnavailable):
        client(transport).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 1


def test_busy_backoff_is_inside_original_total_timeout():
    calls = []

    def transport(request):
        calls.append(request)
        return response(429, {"error": "busy"})

    with pytest.raises(StorageUnavailable, match="超时"):
        client(transport, timeout=0.02).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 1


def test_retry_request_cannot_restart_total_timeout(monkeypatch):
    calls, cancelled = [], []
    clock = 0.0
    new_event_loop = asyncio.events.new_event_loop

    def loop_factory():
        loop = new_event_loop()
        monkeypatch.setattr(loop, "time", lambda: clock)
        return loop

    async def sleep(delay):
        nonlocal clock
        clock += delay
        loop = asyncio.get_running_loop()
        wakeup = loop.create_future()
        # 先让到期的真实 asyncio.timeout 回调执行，再恢复等待任务。
        loop.call_soon(wakeup.set_result, None)
        await wakeup

    async def transport(request):
        calls.append(request)
        try:
            await asyncio.sleep(15 if len(calls) == 1 else 30)
        except asyncio.CancelledError:
            cancelled.append(len(calls))
            raise
        return response(429, {"error": "busy"}) if len(calls) == 1 else response(200, {"ok": True})

    # 虚拟时间：15 + 1 + 30 > 40，但每次请求均 < 40；重置预算会错误成功。
    monkeypatch.setattr(asyncio.events, "new_event_loop", loop_factory)
    monkeypatch.setattr(cloud_images.asyncio, "sleep", sleep)
    monkeypatch.setattr(cloud_images, "BUSY_RETRY_DELAYS", (1,))
    with pytest.raises(StorageUnavailable, match="超时"):
        client(transport, timeout=40).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 2
    assert cancelled == [2]


@pytest.mark.parametrize("error", [httpx.ReadTimeout("unknown result"), OSError("offline")])
def test_transport_failure_is_not_retried(error):
    calls = []

    def transport(request):
        calls.append(request)
        raise error

    with pytest.raises(StorageUnavailable, match="超时"):
        client(transport).thumbnail("img/pn/original", "thumb/pn/image.webp")
    assert len(calls) == 1


def test_cancellation_during_busy_backoff_does_not_send_late_retry():
    calls = []

    async def run():
        busy = asyncio.Event()

        def transport(request):
            calls.append(request)
            busy.set()
            return response(429, {"error": "busy"})

        task = asyncio.create_task(client(transport)._request("thumbnail", {}))
        await busy.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(calls) == 1


@pytest.mark.parametrize("error", [SECRET, [SECRET], {"private": SECRET}])
def test_failure_log_only_includes_whitelisted_metadata(error, caplog):
    def transport(request):
        return response(503, {"error": error, "private": SECRET})

    with caplog.at_level(logging.WARNING, logger=cloud_images.__name__):
        with pytest.raises(StorageUnavailable):
            asyncio.run(
                client(transport)._request(SECRET, {"url": f"https://example.com/{SECRET}"})
            )
    assert [record.getMessage() for record in caplog.records] == [
        "云端图片处理失败 operation=unknown status=503 error=unknown attempt=1"
    ]
    assert SECRET not in caplog.text and "https://" not in caplog.text
