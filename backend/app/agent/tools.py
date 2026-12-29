"""智能体工具清单、显式注册表和统一审计派发入口。"""

import json
import logging

from sqlalchemy.orm import Session

from app import security
from app.agent import skills as skills
from app.agent.diagnostics import report_failure
from app.agent.tool_handlers import commerce, documents, maintenance, parts, playbooks
from app.agent.tool_handlers.commerce import (
    _RANK_ROWS as _RANK_ROWS,
    _RECENT_DAYS_MAX as _RECENT_DAYS_MAX,
    _RECENT_LIMIT_MAX as _RECENT_LIMIT_MAX,
    _get_cancellation_stats,
    _get_inventory,
    _get_profit_ranking,
    _get_purchase_analysis,
    _list_recent_purchases,
    _parse_date as _parse_date,
    _purchase_access_error as _purchase_access_error,
)
from app.agent.tool_handlers.documents import (
    _NO_ACCESS as _NO_ACCESS,
    _READ_ROWS_MAX as _READ_ROWS_MAX,
    _inspect_file,
    _owns as _owns,
    _read_document,
    _read_file_rows,
    _write_excel,
    _write_report,
)
from app.agent.tool_handlers.maintenance import (
    _MAINT_PAGE_ERR as _MAINT_PAGE_ERR,
    _get_maintenance_board,
    _get_maintenance_lines,
    _get_maintenance_projects,
    _movement_parameters as _movement_parameters,
    _search_maintenance_movements,
)
from app.agent.tool_handlers.parts import (
    _BULK_MAX as _BULK_MAX,
    _SEARCH_LIMIT_MAX as _SEARCH_LIMIT_MAX,
    _get_part_overview,
    _lookup_prices_bulk,
    _search_parts,
)
from app.agent.tool_handlers.playbooks import _get_skill, _list_skills

# 兼容原有调用方与服务替换点，沿用处理函数引用的同一服务实例。
from app.services import (
    agent_files as agent_files,
    inventory as inventory,
    maintenance_cost as maintenance_cost,
    part_overview as part_overview,
    part_resolver as part_resolver,
    profit as profit,
    purchase_analysis as purchase_analysis,
    purchase_query as purchase_query,
)
from app.services.maintenance_movement_search import (
    MovementSearchQuery as MovementSearchQuery,
    search_movements as search_movements,
)

_log = logging.getLogger("agent")

# 发给模型的描述保留原顺序，权限在各处理函数中按请求校验。
TOOLS: list[dict] = [
    parts.SEARCH_PARTS,
    parts.GET_PART_OVERVIEW,
    documents.INSPECT_FILE,
    documents.READ_FILE_ROWS,
    parts.LOOKUP_PRICES_BULK,
    documents.WRITE_EXCEL,
    documents.READ_DOCUMENT,
    documents.WRITE_REPORT,
    commerce.LIST_RECENT_PURCHASES,
    commerce.GET_PROFIT_RANKING,
    commerce.GET_PURCHASE_ANALYSIS,
    commerce.GET_INVENTORY,
    maintenance.GET_MAINTENANCE_BOARD,
    maintenance.GET_MAINTENANCE_PROJECTS,
    maintenance.GET_MAINTENANCE_LINES,
    commerce.GET_CANCELLATION_STATS,
    playbooks.LIST_SKILLS,
    playbooks.GET_SKILL,
    maintenance.SEARCH_MAINTENANCE_MOVEMENTS,
]


def _jsonable(data):
    """date/Decimal 等转 JSON 可序列化（工具结果要回灌给模型）。"""
    return json.loads(json.dumps(data, ensure_ascii=False, default=str))


_REGISTRY = {
    "search_parts": _search_parts,
    "search_maintenance_movements": _search_maintenance_movements,
    "get_part_overview": _get_part_overview,
    "get_profit_ranking": _get_profit_ranking,
    "list_recent_purchases": _list_recent_purchases,
    "inspect_file": _inspect_file,
    "read_file_rows": _read_file_rows,
    "read_document": _read_document,
    "lookup_prices_bulk": _lookup_prices_bulk,
    "write_excel": _write_excel,
    "write_report": _write_report,
    "get_purchase_analysis": _get_purchase_analysis,
    "get_inventory": _get_inventory,
    "get_maintenance_board": _get_maintenance_board,
    "get_maintenance_projects": _get_maintenance_projects,
    "get_maintenance_lines": _get_maintenance_lines,
    "get_cancellation_stats": _get_cancellation_stats,
    "list_skills": _list_skills,
    "get_skill": _get_skill,
}


def dispatch(db: Session, name: str, args: dict, ctx: security.UserContext) -> dict:
    """执行一次工具调用：审计 → 派发 → 内部异常脱敏后回灌（不让对话崩掉、也不泄实现细节）。

    业务错由各工具显式 return {"error": 文案}（如"型号不存在""query 不能为空"）——这些是给
    模型自恢复的安全文案，原样回灌。这里的 except 只兜底**未预期的内部异常**（如 SQLAlchemyError
    会把 SQL 语句 + 表/列名带出）。服务端仅记异常类型，回灌给模型/用户固定脱敏文案。
    """
    fn = _REGISTRY.get(name)
    # 模型可自报任意工具名、参数键和值。审计使用注册名白名单及固定大小的摘要。
    audit_name = name if fn is not None else "unknown"
    security.record_access_log(ctx, f"agent_tool:{audit_name}", "agent", {"arg_count": len(args)})
    _log.info("agent tool=%s arg_count=%d", audit_name, len(args))
    if fn is None:
        return {"error": f"未知工具: {name}"}
    try:
        return _jsonable(fn(db, args, ctx))
    except Exception as exc:  # noqa: BLE001
        report_failure("tool", exc, tool=audit_name)
        return {"error": "工具执行失败，请换个方式或稍后重试", "retriable": True, "kind": "internal"}
