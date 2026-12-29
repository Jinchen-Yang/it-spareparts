"""D-0087 仅纯查询可合并，排队不能占用鉴权、登录和写入的资源。"""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings():
    return SimpleNamespace(maintenance_read_acceleration=True, maintenance_read_concurrency=2)


@pytest.fixture
def queue(monkeypatch, settings):
    from app.services import maintenance_read_queue

    monkeypatch.setattr(maintenance_read_queue, "get_settings", lambda: settings)
    return maintenance_read_queue


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0)


def _check_busy(response):
    assert response.status_code == 503
    assert int(response.headers["Retry-After"]) > 0
    assert response.headers["Cache-Control"] == "no-store"


def _client(queue, dependency):
    router = APIRouter(route_class=queue.MaintenanceReadRoute)
    for name in ("board_projects", "board_projects_search", "board_project",
                 "board_project_orders", "search", "login", "save", "board_summary"):
        method = "POST" if name in {"board_projects_search", "login", "save"} else "GET"

        async def endpoint():
            return {"ok": True}

        endpoint.__name__ = name
        deps = [] if name in {"login", "save", "board_summary"} else [Depends(dependency)]
        router.add_api_route("/" + name, endpoint, methods=[method], dependencies=deps)
    app = FastAPI()
    app.include_router(router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.anyio
async def test_admission_before_dependencies_cancel_overflow_and_bypass(queue, settings):
    release = asyncio.Event()
    entered = 0

    async def dependency():
        nonlocal entered
        entered += 1
        if settings.maintenance_read_acceleration:
            await release.wait()

    async with _client(queue, dependency) as client:
        running = [asyncio.create_task(client.get("/search")) for _ in range(12)]
        await _until(lambda: entered == 12)
        waiting = [asyncio.create_task(client.get("/board_project")) for _ in range(160)]
        await _until(lambda: queue.maintenance_read_stats()["waiting"] == 160)
        async with asyncio.timeout(3):
            for path in ("board_projects", "board_project", "board_project_orders", "search"):
                _check_busy(await client.get("/" + path))
            _check_busy(await client.post("/board_projects_search"))
            assert entered == 12
            assert (await client.post("/login")).status_code == 200
            assert (await client.post("/save")).status_code == 200
            assert (await client.get("/board_summary")).status_code == 200
            settings.maintenance_read_acceleration = False
            assert (await client.get("/board_projects")).status_code == 200
            settings.maintenance_read_acceleration = True
        for task in (waiting.pop(), running.pop()):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        await _until(lambda: entered == 14)
        release.set()
        responses = await asyncio.gather(*running, *waiting)
        assert all(r.status_code == 200 for r in responses)
        stats = queue.maintenance_read_stats()
        assert stats["active"] == stats["waiting"] == 0
        assert stats["rejected"] == 5


@pytest.mark.anyio
async def test_queue_timeout_and_dependency_error_return_permits(queue, monkeypatch):
    monkeypatch.setattr(queue, "_WAIT_SECONDS", 0.05)
    release = asyncio.Event()

    async def dependency():
        await release.wait()
        raise HTTPException(403)

    async with _client(queue, dependency) as client:
        running = [asyncio.create_task(client.get("/search")) for _ in range(12)]
        await _until(lambda: queue.maintenance_read_stats()["active"] == 12)
        _check_busy(await client.post("/board_projects_search"))
        assert queue.maintenance_read_stats()["waiting"] == 0
        release.set()
        assert all(r.status_code == 403 for r in await asyncio.gather(*running))
        assert queue.maintenance_read_stats()["active"] == 0


@pytest.mark.anyio
async def test_single_flight_survives_first_and_following_request_cancellation(queue):
    release = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        await release.wait()
        return b"ok"

    tasks = [asyncio.create_task(queue.cached_read(("a", 1), load)) for _ in range(8)]
    await _until(lambda: calls == 1 and queue.maintenance_read_stats()["joined"] == 7)
    for task in tasks[:2]:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    release.set()
    assert await asyncio.gather(*tasks[2:]) == [b"ok"] * 6
    assert await queue.cached_read(("a", 1), load) == b"ok"
    assert calls == 1
    assert queue.maintenance_read_stats()["hits"] == 1
    await queue.cached_read(("a", 2), load)
    assert calls == 2


@pytest.mark.anyio
async def test_shared_error_is_not_cached(queue):
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(0)
            raise TimeoutError("from database")
        return b""

    results = await asyncio.gather(*(queue.cached_read("k", load) for _ in range(3)),
                                   return_exceptions=True)
    assert all(isinstance(error, TimeoutError) and str(error) == "from database"
               for error in results)
    assert await queue.cached_read("k", load) == await queue.cached_read("k", load) == b""
    assert calls == 2


@pytest.mark.anyio
@pytest.mark.parametrize("limit", [1, 2])
async def test_independent_fast_and_heavy_limits(queue, settings, limit):
    settings.maintenance_read_concurrency = limit
    release = asyncio.Event()
    started = []

    async def load(key):
        started.append(key)
        await release.wait()
        return b"ok"

    def submit(key, fast=False):
        return asyncio.create_task(queue.cached_read(key, lambda: load(key), fast=fast))

    tasks = [submit(i) for i in range(6)]
    await _until(lambda: len(started) == limit)
    tasks.extend(submit(i, fast=True) for i in range(6, 12))
    await _until(lambda: len(started) == limit + 4)
    await asyncio.sleep(0)
    assert started == [*range(limit), *range(6, 10)]
    release.set()
    assert await asyncio.gather(*tasks) == [b"ok"] * 12


@pytest.mark.anyio
async def test_internal_queue_expires_without_late_loads(queue, settings, monkeypatch):
    settings.maintenance_read_concurrency = 1
    monkeypatch.setattr(queue, "_WAIT_SECONDS", 0.05)
    release = asyncio.Event()
    started = []

    async def load(key):
        started.append(key)
        await release.wait()
        return b"ok"

    first = asyncio.create_task(queue.cached_read(1, lambda: load(1)))
    await _until(lambda: started == [1])
    with pytest.raises(HTTPException) as error:
        await queue.cached_read(2, lambda: load(2))
    _check_busy(error.value)
    release.set()
    await asyncio.gather(first, return_exceptions=True)
    await _until(lambda: queue.maintenance_read_stats()["inflight"] == 0)
    assert started == [1]
    assert await queue.cached_read(2, lambda: load(2)) == b"ok"


def test_lru_ttl_payload_limit_and_loop_isolation(queue, monkeypatch):
    now = 0.0
    monkeypatch.setattr(queue, "monotonic", lambda: now)
    calls = []

    async def read(key, payload=b"x"):
        async def load():
            calls.append(key)
            return payload

        return await queue.cached_read(key, load)

    async def exercise():
        nonlocal now
        for key in range(256):
            await read(key)
        await read(0)
        await read(256)
        await read(1)
        assert calls == [*range(257), 1]
        now = 4.99
        await read(0)
        assert len(calls) == 258
        now = 5
        await read(0)
        assert len(calls) == 259
        budget = 16 * 1024 * 1024
        await read(2, b"z" * budget)
        await read(3, b"z" * (budget + 1))
        assert queue.maintenance_read_stats()["cache_bytes"] == budget
        await read(3)
        await read(2)
        assert calls[-4:] == [2, 3, 3, 2]

    asyncio.run(exercise())
    assert asyncio.run(read(2, b"fresh")) == b"fresh"
