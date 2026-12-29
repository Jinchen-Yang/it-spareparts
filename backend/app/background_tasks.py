"""主站后台任务的创建、启动和关停。由应用生命周期在放行后统一管理。"""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from app.config import Settings
from app.db import SessionLocal
from app.services import maintenance_board_worker, master_recompute
from app.services.catalog_delivery import DeliveryWorker
from app.services.cycle_sell_delivery import SellIntentWorker
from app.services.import_job_queue import BatchImportWorker

_log = logging.getLogger("startup")


async def _run_governance_recompute(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(master_recompute.process_pending, SessionLocal):
                continue
        except Exception:
            _log.exception("无法处理治理重算作业")
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except TimeoutError:
            pass


@asynccontextmanager
async def background_workers(settings: Settings):
    async with AsyncExitStack() as stack:
        for worker in (DeliveryWorker(settings), SellIntentWorker(settings), BatchImportWorker()):
            await worker.start()
            stack.push_async_callback(worker.close)
        stop = asyncio.Event()
        tasks = [asyncio.create_task(_run_governance_recompute(stop))]
        tasks.append(asyncio.create_task(maintenance_board_worker.watch(
            stop, interval=settings.maintenance_board_refresh_seconds,
            precompute=settings.maintenance_board_precompute,
        )))
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(*tasks)
