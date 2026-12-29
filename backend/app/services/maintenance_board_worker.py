"""D-0087. Rebuild only invalid project inputs, outside the request path."""
import asyncio
import logging

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import engine

_log = logging.getLogger(__name__)


def start_board_read(db: Session) -> None:
    """Only opt in before the first scope query, never change an existing transaction."""
    if get_settings().maintenance_board_precompute and not db.in_transaction():
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        db.info["maintenance_snapshot"] = True


def rebuild_once() -> int | None:
    from app.services.maintenance_board_snapshot import build_rows
    from app.services.maintenance_board_store import rebuild

    return rebuild(engine, build_rows)


async def watch(stop: asyncio.Event, *, interval: float, precompute: bool = True) -> None:
    # Multiple application workers may poll. The database elects a single builder.
    from app.services.maintenance_board_store import EventCompactor

    compactor = None if precompute else EventCompactor()
    while not stop.is_set():
        try:
            if compactor is None:
                refreshed = await asyncio.to_thread(rebuild_once)
                if refreshed:
                    _log.info("维保项目汇总已更新 %d 项", refreshed)
            else:
                await asyncio.to_thread(compactor.run, engine)
        except Exception as exc:
            # SQL exceptions may contain customer data. Invalid inputs continue to use live queries.
            _log.warning("维保项目%s失败，保留回源查询 (%s)",
                         "汇总重建" if precompute else "事件归并", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
