"""智能体公开参数、派发绑定与实际授权上下文。"""

from unittest.mock import Mock

import pytest

from app import config, security
from app.agent import tools
from app.agent.tool_handlers import maintenance

# 顺序也属于模型请求合同。参数和必填项按原声明排列。
EXPECTED = [
    ("search_parts", "query limit", "query"),
    ("get_part_overview", "pn_std", "pn_std"),
    ("inspect_file", "file_id", "file_id"),
    ("read_file_rows", "file_id sheet start_row max_rows", "file_id"),
    ("lookup_prices_bulk", "queries", "queries"),
    ("write_excel", "base_file_id sheet cells output_name", "cells"),
    ("read_document", "file_id", "file_id"),
    ("write_report", "title headers rows money_cols output_name", "headers rows"),
    ("list_recent_purchases", "query days supplier limit", ""),
    ("get_profit_ranking", "dimension date_from date_to", "dimension"),
    ("get_purchase_analysis", "days q supplier top exclude_designated", ""),
    ("get_inventory", "query limit", ""),
    ("get_maintenance_board", "status", ""),
    ("get_maintenance_projects", "q top", ""),
    ("get_maintenance_lines", "project month page", "project"),
    ("get_cancellation_stats", "granularity days", ""),
    ("list_skills", "", ""),
    ("get_skill", "skill", "skill"),
    (
        "search_maintenance_movements",
        "q field entity project_ids match_mode statuses page page_size",
        "q",
    ),
]


def test_model_contract_and_dispatch_bindings():
    assert len(tools.TOOLS) == len(tools._REGISTRY) == len(EXPECTED)
    for spec, (name, arguments, required) in zip(tools.TOOLS, EXPECTED, strict=True):
        assert spec["type"] == "function"
        function = spec["function"]
        assert function["name"] == name
        params = function["parameters"]
        assert list(params["properties"]) == arguments.split()
        assert params.get("required", []) == required.split()
        assert tools._REGISTRY[name] is getattr(tools, "_" + name)


@pytest.mark.parametrize("name, key, service", [
    ("inspect_file", "file_id", "inspect_file"),
    ("read_file_rows", "file_id", "read_rows"),
    ("read_document", "file_id", "read_document"),
    ("write_excel", "base_file_id", "write_excel"),
])
def test_dispatch_rejects_foreign_files_before_service_call(monkeypatch, name, key, service):
    ctx = security.UserContext(user_id="reader", role="readonly", is_authenticated=True)
    audit, call = Mock(), Mock()
    monkeypatch.setattr(security, "record_access_log", audit)
    monkeypatch.setattr(tools.agent_files, "owner_of", lambda _: "someone-else")
    monkeypatch.setattr(tools.agent_files, service, call)
    result = tools.dispatch(None, name, {key: "foreign", "role": "admin"}, ctx)
    assert result == tools._NO_ACCESS
    call.assert_not_called()
    audit.assert_called_once_with(ctx, f"agent_tool:{name}", "agent", {"arg_count": 2})


def test_movement_scope_checked_on_each_dispatch(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_RBAC", True)
    monkeypatch.setattr(security, "record_access_log", Mock())
    search = Mock(return_value={"items": []})
    monkeypatch.setattr(maintenance, "search_movements", search)
    ctx = security.UserContext(
        user_id="reader", role="sales", is_authenticated=True,
        permissions={"page_maintenance": True, "own_maintenance_projects_only": True},
    )
    args = {"q": "ABC", "project_ids": ["P1"], "page_size": 100}
    result = tools.dispatch(None, "search_maintenance_movements", args, ctx)
    assert result == {"items": []}
    _, query, actual = search.call_args.args
    assert actual is ctx
    assert query.project_ids == ["P1"] and query.page_size == 50
    ctx.permissions["page_maintenance"] = False
    assert "error" in tools.dispatch(None, "search_maintenance_movements", args, ctx)
    search.assert_called_once()
