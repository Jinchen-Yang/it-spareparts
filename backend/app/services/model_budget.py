"""本系统所有GLM凭据跨进程共用10槽；独立短连接，不借用/锁住任何业务事务。"""

import asyncio
import hashlib
from contextlib import asynccontextmanager

import psycopg
from sqlalchemy.engine import make_url

GLM_SLOTS = 10
WAIT_SECONDS = 5
HEARTBEAT_SECONDS = 0.5


class ModelBudgetBusy(Exception):
    """仅固定错误，不公开数据库地址或凭据。"""


def _slot_key(slot: int) -> int:
    # 无法从不同API key推导同一计费账号，因此保守按系统所有GLM合计10槽。
    # 固定命名空间哈希，不把任何模型凭据发给PG或日志。
    digest = hashlib.sha256(f"it-shop:glm-budget:system:v1:{slot}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


async def _connect(settings):
    url = make_url(settings.database_url.get_secret_value())
    return await psycopg.AsyncConnection.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=url.database,
        user=url.username,
        password=url.password,
        autocommit=True,
        connect_timeout=3,
        options="-c statement_timeout=1000",
        # 不复制任意SQLAlchemy查询参数；生产连接本身使用相同私网PG。
    )


@asynccontextmanager
async def provider_slot(settings, provider: str, api_key: str):
    """等待最多5秒且包含在调用者总deadline中；断连/异常/取消均释放会话锁。"""
    if provider != "glm":
        yield
        return
    connection = None
    monitor = None
    owner = asyncio.current_task()
    original_cancelling = owner.cancelling()
    interrupted = False

    async def check_connection():
        async with asyncio.timeout(2):
            await connection.execute("SELECT 1")

    async def watch():
        nonlocal interrupted
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await check_connection()
        except (psycopg.Error, OSError, TimeoutError):
            interrupted = True
            owner.cancel()  # 使失去PG会话锁的本地HTTP及时退出，而非继续提交结果。

    try:
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                connection = await _connect(settings)
                acquired = False
                while not acquired:
                    for slot in range(GLM_SLOTS):
                        cursor = await connection.execute(
                            "SELECT pg_try_advisory_lock(%s)", (_slot_key(slot),)
                        )
                        acquired = (await cursor.fetchone())[0]
                        if acquired:
                            break
                    if not acquired:
                        await asyncio.sleep(0.1)
        except (TimeoutError, psycopg.Error, ValueError, OSError):
            raise ModelBudgetBusy("模型请求繁忙，请稍后重试") from None
        monitor = asyncio.create_task(watch())
        try:
            yield
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
            monitor = None
            # 请求早于下一次心跳完成时，也核验持锁session仍可用再返回结果。
            await check_connection()
        except asyncio.CancelledError:
            if interrupted:
                remaining = owner.uncancel()  # 仅移除本监测器的一次取消。
                if remaining > original_cancelling:
                    raise  # 同时发生的外部取消/总deadline必须继续传播。
                raise ModelBudgetBusy("模型配额连接中断，请稍后重试") from None
            raise
        except (psycopg.Error, OSError, TimeoutError):
            raise ModelBudgetBusy("模型配额连接中断，请稍后重试") from None
    finally:
        if monitor is not None:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
        if connection is not None:
            # close终止持锁的独立session，连通性失败也不把锁归还到连接池。
            await connection.close()
