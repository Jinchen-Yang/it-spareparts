"""Agent 的异常日志只允许固定事件、注册工具、异常类型与请求号。"""

import logging
from typing import Literal

from app.http_access import current_request_id

_log = logging.getLogger("agent")


def report_failure(
    operation: Literal["chat", "stream", "session_stream", "checkpoint", "tool"],
    exc: Exception,
    *,
    tool: str | None = None,
) -> None:
    _log.error(
        "agent_failed operation=%s tool=%s error_type=%s request_id=%s",
        operation,
        tool,
        type(exc).__name__,
        current_request_id.get(),
    )
