"""跨任务线程的真实同步调用调度；不发网络请求。"""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from app.agents import worker
from app.agents.images import CloudResearchImages


class BlockingCloud:
    def __init__(self):
        self.started, self.release = Event(), Event()
        self.lock = Lock()
        self.calls = []
        self.active = self.peak = 0

    def discover_remote_images(self, url):
        with self.lock:
            self.calls.append(url)
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.started.set()
        try:
            assert self.release.wait(5), "测试必须释放阻塞的云调用"
            time.sleep(0.002)
            return [SimpleNamespace(source_url=url, url=f"{url}/image.jpg")]
        finally:
            with self.lock:
                self.active -= 1

    def inspect(self, *args):
        return "employee-upload"


def test_ten_worker_loops_with_three_discoveries_share_one_cloud_slot():
    cloud = BlockingCloud()
    importer = CloudResearchImages(None, cloud, None, None)
    ready = Barrier(11)
    text_finished = []
    context = ContextVar("request-context")
    original = cloud.discover_remote_images

    def discover(url):
        assert context.get() == url.rsplit("/", 1)[0]
        return original(url)

    cloud.discover_remote_images = discover

    async def research(number):
        context.set(f"https://example.com/{number}")
        tasks = [
            asyncio.create_task(importer.discover_images(f"https://example.com/{number}/{index}"))
            for index in range(3)
        ]
        await asyncio.sleep(0)  # 三个发现调用全部提交后，文字阶段仍可继续。
        with cloud.lock:
            text_finished.append(number)
        ready.wait(5)
        return await asyncio.gather(*tasks)

    try:
        with ThreadPoolExecutor(max_workers=10) as jobs:
            futures = [jobs.submit(asyncio.run, research(number)) for number in range(10)]
            try:
                ready.wait(5)
                assert cloud.started.wait(5)
                assert len(text_finished) == 10
                assert cloud.active == cloud.peak == 1
            finally:
                cloud.release.set()
            results = [future.result(timeout=5) for future in futures]
        assert len(cloud.calls) == 30
        assert cloud.peak == 1 and cloud.active == 0
        assert len({entry[0] for job in results for entry in job}) == 30
    finally:
        cloud.release.set()
        importer.close()


def test_cancelled_queued_discovery_never_calls_cloud():
    cloud = BlockingCloud()
    importer = CloudResearchImages(None, cloud, None, None)

    async def run():
        first = asyncio.create_task(importer.discover_images("https://example.com/first"))
        assert await asyncio.to_thread(cloud.started.wait, 5)
        cancelled = asyncio.create_task(importer.discover_images("https://example.com/cancelled"))
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        last = asyncio.create_task(importer.discover_images("https://example.com/last"))
        await asyncio.sleep(0)
        cloud.release.set()
        await asyncio.gather(first, last)

    try:
        asyncio.run(run())
        assert cloud.calls == ["https://example.com/first", "https://example.com/last"]
    finally:
        cloud.release.set()
        importer.close()


def test_running_cancellation_keeps_slot_across_event_loops_without_blocking_employee_upload():
    cloud = BlockingCloud()
    importer = CloudResearchImages(None, cloud, None, None)

    async def cancel_running():
        first = asyncio.create_task(importer.discover_images("https://example.com/first"))
        assert await asyncio.to_thread(cloud.started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    async def next_loop():
        following = asyncio.create_task(importer.discover_images("https://example.com/following"))
        await asyncio.sleep(0)
        # 员工调用原云协议可立即执行，不需要等待 AI 的专用执行器。
        assert await asyncio.to_thread(cloud.inspect, "uploads/staff/file", "image/png") == (
            "employee-upload"
        )
        assert cloud.calls == ["https://example.com/first"]
        assert cloud.active == 1 and not following.done()
        cloud.release.set()
        return await following

    try:
        asyncio.run(cancel_running())
        assert cloud.active == 1
        assert asyncio.run(next_loop()) == ["https://example.com/following/image.jpg"]
        assert cloud.peak == 1
    finally:
        cloud.release.set()
        importer.close()


def test_worker_keeps_process_lock_until_cancelled_cloud_call_finishes(monkeypatch):
    cloud = BlockingCloud()
    importer = CloudResearchImages(None, cloud, None, None)
    draining, unlocked = Event(), Event()
    stopping = Event()
    stopping.set()
    original_drain = importer.drain

    def drain():
        draining.set()
        original_drain()

    @contextmanager
    def lock(database):
        try:
            yield lambda: None
        finally:
            unlocked.set()

    async def cancel_running():
        task = asyncio.create_task(importer.discover_images("https://example.com/running"))
        assert await asyncio.to_thread(cloud.started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(worker, "research_worker_lock", lock)
    monkeypatch.setattr(importer, "drain", drain)
    try:
        asyncio.run(cancel_running())
        with ThreadPoolExecutor(max_workers=1) as driver:
            result = driver.submit(
                worker.run_worker,
                None,
                None,
                SimpleNamespace(ai_worker_concurrency=10),
                image_importer=importer,
                stopping=stopping,
            )
            try:
                assert draining.wait(5)
                assert not unlocked.is_set() and not result.done()
            finally:
                cloud.release.set()
            assert result.result(timeout=5) == 0
        assert unlocked.is_set() and cloud.active == 0
        # drain 只是等待收尾，同一实例仍可用于后续领取。
        assert asyncio.run(importer.discover_images("https://example.com/next"))
    finally:
        cloud.release.set()
        importer.close()


def test_failed_cloud_call_does_not_hold_slot_for_next_event_loop():
    def fail():
        raise ValueError("offline failure")

    importer = CloudResearchImages(None, None, None, None)
    try:
        with pytest.raises(ValueError, match="offline failure"):
            asyncio.run(importer._cloud_call(fail))
        assert asyncio.run(importer._cloud_call(lambda: "next")) == "next"
    finally:
        importer.close()
