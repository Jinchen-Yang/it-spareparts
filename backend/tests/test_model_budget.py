"""跨独立PG连接共享预算；不调用模型，不使用任何生产凭据。"""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import uuid4

import httpx
import pytest

from app.agents import adapters
from app.agents.contracts import ResearchError
from app.services import model_budget, vision
from app.services.model_budget import ModelBudgetBusy, provider_slot


def test_ten_independent_sessions_bound_all_glm_keys_and_release_on_cancel(
    postgres_settings, monkeypatch
):
    monkeypatch.setattr(model_budget, "WAIT_SECONDS", 0.15)
    key = "synthetic-" + uuid4().hex

    async def run():
        async with AsyncExitStack() as stack:
            for _ in range(10):
                await stack.enter_async_context(provider_slot(postgres_settings, "glm", key))
            with pytest.raises(ModelBudgetBusy):
                async with provider_slot(postgres_settings, "glm", key):
                    pytest.fail("第11条相同凭据请求不能进入")
            with pytest.raises(ModelBudgetBusy):
                async with provider_slot(postgres_settings, "glm", key + "-independent"):
                    pytest.fail("不同GLM key同样共享本系统10槽")
        # 连接关闭后同一凭据全部10槽都可再领取。
        async with AsyncExitStack() as stack:
            for _ in range(10):
                await stack.enter_async_context(provider_slot(postgres_settings, "glm", key))

        entered = asyncio.Event()

        async def in_flight():
            async with provider_slot(postgres_settings, "glm", key):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(in_flight())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with AsyncExitStack() as stack:
            for _ in range(10):
                await stack.enter_async_context(provider_slot(postgres_settings, "glm", key))

    asyncio.run(run())


def test_waiting_cancel_and_body_error_release_without_business_transaction(
    postgres_settings, monkeypatch
):
    monkeypatch.setattr(model_budget, "GLM_SLOTS", 1)
    key = "synthetic-" + uuid4().hex

    async def run():
        async with provider_slot(postgres_settings, "glm", key):

            async def waiting():
                async with provider_slot(postgres_settings, "glm", key):
                    pytest.fail("held slot cannot be acquired")

            task = asyncio.create_task(waiting())
            await asyncio.sleep(0.08)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        with pytest.raises(RuntimeError, match="test-body"):
            async with provider_slot(postgres_settings, "glm", key):
                raise RuntimeError("test-body")
        async with provider_slot(postgres_settings, "glm", key):
            pass

    asyncio.run(run())


def test_deepseek_does_not_use_glm_database_budget(postgres_settings, monkeypatch):
    async def forbidden(*_):
        pytest.fail("DeepSeek不使用GLM10槽")

    monkeypatch.setattr(model_budget, "_connect", forbidden)

    async def run():
        async with provider_slot(postgres_settings, "deepseek", "synthetic"):
            pass

    asyncio.run(run())


def test_database_failure_is_safe_and_models_fail_closed(postgres_settings, monkeypatch):
    async def broken(*_):
        raise OSError("private-db-host-and-password")

    monkeypatch.setattr(model_budget, "_connect", broken)
    monkeypatch.setattr(vision, "provider_slot", provider_slot)
    monkeypatch.setattr(adapters, "provider_slot", provider_slot)
    settings = postgres_settings.model_copy(
        update={
            "vision_model_provider": "glm",
            "vision_model_name": "glm-test",
            "vision_model_base_url": "https://model.invalid/v4",
            "vision_model_api_key": __import__("pydantic").SecretStr("synthetic"),
            "search_model_provider": "glm",
            "search_model_name": "glm-test",
            "search_model_api_key": __import__("pydantic").SecretStr("synthetic"),
        }
    )

    def forbidden(*_):
        pytest.fail("没有共享槽时不能发模型请求")

    async def run():
        with pytest.raises(ModelBudgetBusy) as error:
            async with provider_slot(settings, "glm", "synthetic"):
                pytest.fail("unreachable")
        assert "private-" not in str(error.value)
        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
            with pytest.raises(vision.VisionBusy):
                await vision.create_vision(settings, client=client).recognize_pn(
                    "https://images.invalid/test.png", "image/png"
                )
        with pytest.raises(ResearchError, match="并发繁忙"):
            await adapters.HTTPResearch(settings, transport=httpx.MockTransport(forbidden)).search(
                "SYNTHETIC-PN"
            )

    asyncio.run(run())


def test_shared_budget_wait_is_inside_vision_total_deadline(postgres_settings, monkeypatch):
    @asynccontextmanager
    async def slow_slot(*_):
        await asyncio.sleep(1)
        yield

    monkeypatch.setattr(vision, "provider_slot", slow_slot)
    settings = postgres_settings.model_copy(
        update={
            "vision_model_provider": "glm",
            "vision_model_name": "glm-test",
            "vision_model_base_url": "https://model.invalid/v4",
            "vision_model_api_key": __import__("pydantic").SecretStr("synthetic"),
            "vision_model_timeout_seconds": 0.03,
        }
    )

    async def run():
        with pytest.raises(vision.VisionTimeout):
            await vision.create_vision(settings).recognize_pn(
                "https://images.invalid/a.png", "image/png"
            )
        # 总超时释放进程内OCR槽，不影响后续用户。
        assert vision._VISION_SLOTS.acquire(blocking=False)
        assert vision._VISION_SLOTS.acquire(blocking=False)
        vision._VISION_SLOTS.release()
        vision._VISION_SLOTS.release()

    asyncio.run(run())


def test_lost_budget_session_cancels_inflight_http_and_returns_safe_busy(
    postgres_settings, monkeypatch
):
    from pydantic import SecretStr

    original_connect = model_budget._connect
    pids = []

    async def observed_connect(settings):
        connection = await original_connect(settings)
        pids.append(connection.info.backend_pid)
        return connection

    monkeypatch.setattr(model_budget, "_connect", observed_connect)
    monkeypatch.setattr(model_budget, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(vision, "provider_slot", provider_slot)
    settings = postgres_settings.model_copy(
        update={
            "vision_model_provider": "glm",
            "vision_model_name": "glm-test",
            "vision_model_base_url": "https://model.invalid/v4",
            "vision_model_api_key": SecretStr("synthetic"),
        }
    )

    async def run():
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def held_http(request):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async with httpx.AsyncClient(transport=httpx.MockTransport(held_http)) as client:
            task = asyncio.create_task(
                vision.create_vision(settings, client=client).recognize_pn(
                    "https://images.invalid/a.png", "image/png"
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert len(pids) == 1
            # 仅终止本用例创建的专属预算连接，不触及业务会话或其他测试连接。
            controller = await original_connect(settings)
            try:
                cursor = await controller.execute("SELECT pg_terminate_backend(%s)", (pids[0],))
                assert (await cursor.fetchone())[0]
            finally:
                await controller.close()
            with pytest.raises(vision.VisionBusy):
                await asyncio.wait_for(task, timeout=3)
            assert cancelled.is_set()
        async with AsyncExitStack() as stack:
            for _ in range(10):
                await stack.enter_async_context(provider_slot(settings, "glm", "synthetic"))

    asyncio.run(run())


def test_external_cancel_racing_lost_lock_is_not_converted_to_busy(postgres_settings, monkeypatch):
    import psycopg

    monkeypatch.setattr(model_budget, "HEARTBEAT_SECONDS", 0.001)
    target = None

    class Cursor:
        async def fetchone(self):
            return (True,)

    class Connection:
        closed = False

        async def execute(self, statement, params=()):
            if statement == "SELECT 1":
                # 独立外部取消恰好与心跳失锁同一事件循环轮次发生。
                target.cancel()
                raise psycopg.OperationalError("synthetic disconnected")
            return Cursor()

        async def close(self):
            self.closed = True

    connection = Connection()

    async def connected(_):
        return connection

    monkeypatch.setattr(model_budget, "_connect", connected)

    async def run():
        nonlocal target

        async def request():
            async with provider_slot(postgres_settings, "glm", "synthetic"):
                await asyncio.Event().wait()

        target = asyncio.create_task(request())
        with pytest.raises(asyncio.CancelledError):
            await target
        assert connection.closed

    asyncio.run(run())
