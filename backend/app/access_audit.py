"""访问及安全审计使用独立短事务。失败仅发送可统计的脱敏告警。"""

import json
import logging
from datetime import date, time
from typing import Any, Literal

from app import config
from app.http_access import current_request_id

_log = logging.getLogger("access")
AuditKind = Literal["access", "security"]


def report_audit_failure(kind: AuditKind, exc: Exception) -> None:
    """只记录可用于告警及关联请求的字段，异常文本可能含 SQL 与业务参数。"""
    fields = {
        "event": "audit_write_failed",
        "audit_kind": kind,
        "error_type": type(exc).__name__,
        "request_id": current_request_id.get(),
    }
    _log.error(
        "audit_write_failed kind=%s error_type=%s request_id=%s",
        kind,
        fields["error_type"],
        fields["request_id"],
        extra=fields,
    )


def _json_log_detail(detail: dict | None) -> dict | None:
    """为 JSONB 生成独立快照，保留日期、Decimal 和 UUID 的文本精度。"""

    def encode(value: Any) -> Any:
        if isinstance(value, (date, time)):
            return value.isoformat()
        if isinstance(value, (set, frozenset)):
            return sorted(value, key=lambda item: (type(item).__name__, str(item)))
        return str(value)

    return json.loads(json.dumps(detail, default=encode))


def write_audit_event(
    kind: AuditKind,
    *,
    username: str | None,
    role: str | None,
    action: str,
    resource: str | None,
    detail: dict | None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    if not config.ENABLE_ACCESS_LOG:
        return
    try:
        from app.db import SessionLocal
        from app.models.system import SysAccessLog

        db = SessionLocal()
        try:
            # 登录尝试名等输入可以超过列宽，截断后保留事件。
            db.add(
                SysAccessLog(
                    username=username[:64] if username else None,
                    role=role,
                    action=action[:64],
                    resource=str(resource)[:500] if resource else None,
                    detail=_json_log_detail(detail),
                    ip_address=ip[:64] if ip else None,
                    user_agent=user_agent[:300] if user_agent else None,
                )
            )
            db.commit()
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 —— 审计失败不能打断业务
        report_audit_failure(kind, exc)
