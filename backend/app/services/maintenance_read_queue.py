"""D-0087 维保读请求限流。单个 ASGI 事件循环内合并已授权的纯查询。"""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from time import monotonic

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute

from app.config import get_settings

_METHODS = {
    "board_projects": "GET",
    "board_projects_search": "POST",
    "board_project": "GET",
    "board_project_orders": "GET",
    "search": "GET",
}
_REQUESTS = 12
_MAX_WAITERS = 160
_WAIT_SECONDS = 30
_TTL = 5
_CACHE_ENTRIES = 256
_CACHE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class UncachedRead:
    """本轮等待者可拿去独立复核，但不能挂在原缓存键上的结果。"""

    data: bytes
    stamp: tuple
    revision: str


class _Flight:
    task: asyncio.Task[bytes | UncachedRead]
    users = 0
    started = False


class _State:
    def __init__(self):
        self.requests = asyncio.Semaphore(_REQUESTS)
        self.heavy = asyncio.Semaphore(get_settings().maintenance_read_concurrency)
        self.fast = asyncio.Semaphore(4)
        self.active = self.waiting = self.peak_waiting = 0
        self.rejected = self.timeouts = 0
        self.wait_seconds = self.load_wait_seconds = 0.0
        self.loads = self.fast_loads = self.load_errors = 0
        self.hits = self.joined = 0
        self.flights: dict[Hashable, _Flight] = {}
        self.cache: OrderedDict[Hashable, tuple[float, bytes]] = OrderedDict()
        self.cache_bytes = 0

    def busy(self, *, timeout=False):
        self.rejected += 1
        self.timeouts += int(timeout)
        return HTTPException(
            503, "查询繁忙，请稍后重试",
            headers={"Retry-After": "1", "Cache-Control": "no-store"},
        )

    async def admit(self):
        if not self.requests.locked():
            await self.requests.acquire()
            return
        if self.waiting >= _MAX_WAITERS:
            raise self.busy()
        self.waiting += 1
        self.peak_waiting = max(self.peak_waiting, self.waiting)
        start = monotonic()
        try:
            async with asyncio.timeout(_WAIT_SECONDS):
                await self.requests.acquire()
        except TimeoutError:
            raise self.busy(timeout=True) from None
        finally:
            self.wait_seconds += monotonic() - start
            self.waiting -= 1

    def lookup(self, key):
        entry = self.cache.pop(key, None)
        if entry is not None:
            expires, data = entry
            if expires > monotonic():
                self.hits += 1
                self.cache[key] = entry
                return data
            self.cache_bytes -= len(data)
        return None

    def remember(self, key, data):
        if len(data) > _CACHE_BYTES:
            return
        self.cache[key] = (monotonic() + _TTL, data)
        self.cache_bytes += len(data)
        while len(self.cache) > _CACHE_ENTRIES or self.cache_bytes > _CACHE_BYTES:
            _, (_, removed) = self.cache.popitem(last=False)
            self.cache_bytes -= len(removed)

    async def run(self, flight, key, load, fast):
        start = monotonic()
        slot = self.fast if fast else self.heavy
        try:
            async with asyncio.timeout(_WAIT_SECONDS):
                await slot.acquire()
        except TimeoutError:
            raise self.busy(timeout=True) from None
        finally:
            self.load_wait_seconds += monotonic() - start
        try:
            flight.started = True
            self.loads += 1
            self.fast_loads += int(fast)
            result = await load()
            if isinstance(result, bytes):
                self.remember(key, result)
            return result
        except Exception:
            self.load_errors += 1
            raise
        finally:
            slot.release()

    def start(self, key, load, fast):
        # 即使调用方全部断开，也限制后台任务总数。正常入口同时只有 12 个请求。
        if len(self.flights) >= _MAX_WAITERS:
            raise self.busy()
        flight = _Flight()
        self.flights[key] = flight
        flight.task = asyncio.create_task(self.run(flight, key, load, fast))

        def done(task):
            if self.flights.get(key) is flight:
                del self.flights[key]
            if not task.cancelled():
                task.exception()  # 最后一个等待者可能已离开。

        flight.task.add_done_callback(done)
        return flight


def _state() -> _State:
    # 循环持有状态，避免全局表经 Semaphore 反向引用已退出的 TestClient 循环。
    loop = asyncio.get_running_loop()
    state = getattr(loop, "_itsp_maintenance_reads", None)
    if state is None:
        state = _State()
        setattr(loop, "_itsp_maintenance_reads", state)
    return state


class MaintenanceReadRoute(APIRoute):
    """仅在指定的项目墙和型号查询入口，解析请求体和鉴权依赖前排队。"""

    def get_route_handler(self):
        handler = super().get_route_handler()
        method = _METHODS.get(self.endpoint.__name__)
        if method is None:
            return handler

        async def admitted(request: Request):
            if request.method != method or not get_settings().maintenance_read_acceleration:
                return await handler(request)
            state = _state()
            await state.admit()
            state.active += 1
            try:
                return await handler(request)
            finally:
                state.active -= 1
                state.requests.release()

        return admitted


async def cached_read(
    key: Hashable, load: Callable[[], Awaitable[bytes | UncachedRead]], *, fast: bool = False,
) -> bytes | UncachedRead:
    """key 须含权限及数据版本。load 持有自己的限时短事务，不能借用请求 Session。

    调用方逐请求鉴权、审计并在返回前复核版本。fast 只决定首次回源的并发池。
    """
    state = _state()
    data = state.lookup(key)
    if data is not None:
        return data
    flight = state.flights.get(key)
    if flight is None:
        flight = state.start(key, load, fast)
    else:
        state.joined += 1
    flight.users += 1
    deadline = asyncio.timeout(_WAIT_SECONDS)
    try:
        async with deadline:
            return await asyncio.shield(flight.task)
    except TimeoutError:
        if not deadline.expired():
            raise  # 回源自身的 TimeoutError。
        raise state.busy(timeout=True) from None
    finally:
        flight.users -= 1
        # 已开始的同步 SQL 可能在线程中执行，必须等它结束再释放并发槽。
        if not flight.users and not flight.started and not flight.task.done():
            del state.flights[key]
            flight.task.cancel()


def maintenance_read_stats() -> dict[str, int]:
    """当前事件循环的累计次数、排队耗时和瞬时占用，不记录账号、查询词或缓存键。"""
    state = _state()
    return {
        "active": state.active, "waiting": state.waiting, "peak_waiting": state.peak_waiting,
        "rejected": state.rejected, "timeouts": state.timeouts,
        "wait_ms": round(state.wait_seconds * 1000),
        "load_wait_ms": round(state.load_wait_seconds * 1000),
        "loads": state.loads, "fast_loads": state.fast_loads, "load_errors": state.load_errors,
        "inflight": len(state.flights), "hits": state.hits, "joined": state.joined,
        "cache_entries": len(state.cache), "cache_bytes": state.cache_bytes,
    }
