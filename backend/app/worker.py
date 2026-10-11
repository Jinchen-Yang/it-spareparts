"""步骤 0 的待机入口；PostgreSQL 任务队列在步骤 2 实现。"""

import logging
import signal
from threading import Event

from app.config import get_settings


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    logger = logging.getLogger(__name__)
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    logger.info("worker 骨架已启动；步骤 2 前仅待机，不领取或处理任务")
    stopping.wait()
    logger.info("worker 已收到终止信号，正常退出")


if __name__ == "__main__":
    main()
