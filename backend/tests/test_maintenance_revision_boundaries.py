"""项目工作簿每个根事务只能递增一次，新增写入点须复核持锁及保存点语义。"""

import ast
from pathlib import Path


APP = Path(__file__).resolve().parents[1] / "app"
STATE = "services/maintenance_workbook_state.py"
# 每个调用模块的现有上限，删减调用无需保留占位。共享实现自身不计入。
_CALL_LIMITS = {
    "etl/loader_common.py": 1,
    "etl/loader_expense.py": 1,
    "etl/loader_maintenance.py": 1,
    "services/maintenance_bulk_import.py": 2,
    "services/maintenance_collection_milestone_restore.py": 1,
    "services/maintenance_collection_plan_imports.py": 1,
    "services/maintenance_collection_reminders.py": 1,
    "services/maintenance_cost.py": 1,
    "services/maintenance_demand_manual.py": 3,
    "services/maintenance_demands.py": 1,
    "services/maintenance_expense_collection_workbook.py": 1,
    "services/maintenance_ledger.py": 1,
    "services/maintenance_manager_workbook_adapter.py": 1,
    "services/maintenance_manual_site_issue.py": 2,
    "services/maintenance_project_assignments.py": 2,
    "services/maintenance_project_catalog.py": 2,
    "services/maintenance_project_commands.py": 1,
    "services/maintenance_project_identity.py": 1,
    "services/maintenance_project_master_workbook.py": 1,
    "services/maintenance_master/legacy_apply.py": 2,
    "services/maintenance_project_operations.py": 19,
    "services/maintenance_project_workbook_adapter.py": 1,
    "services/maintenance_site_issue_line_correction.py": 1,
    "services/maintenance_source_assignments.py": 4,
    "services/maintenance_source_cancel_cascade.py": 1,
    "services/maintenance_wbdd_sync.py": 1,
}


# 这三处维护独立的合同或询价版本，例外限定到原函数和写入对象。
_OTHER_REVISIONS = {
    ("services/maintenance_roundtrip.py", "_update_contract_states"): "state.revision",
    ("services/presales/inquiries.py", "resubmit"): "inquiry.revision",
    ("services/presales/inquiries.py", "append_lines"): "inquiry.revision",
}


def _violations(path, source):
    if path == STATE:
        return
    if b"revision" not in source and b"_workbook_data_version" not in source:
        return
    tree = ast.parse(source, filename=path)
    other_writes = {
        node.target for fn in tree.body
        if isinstance(fn, ast.FunctionDef) and (path, fn.name) in _OTHER_REVISIONS
        for node in ast.walk(fn) if isinstance(node, ast.AugAssign)
        and ast.unparse(node.target) == _OTHER_REVISIONS[path, fn.name]
    }
    aliases = {a.asname: a.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
               for a in node.names if a.asname}
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and node.attr == "revision":
            if node in other_writes:
                continue
            yield f"{path}:{node.lineno} direct revision write"
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            name = aliases.get(node.func.id, node.func.id)
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        else:
            continue
        if name in {"bump_workbook_revision", "bump_locked_workbook_revision"}:
            count += 1
            if count > _CALL_LIMITS.get(path, 0):
                yield f"{path}:{node.lineno} review new {name} call"
        if name == "_workbook_data_version":
            # 旧操作服务在状态行尚不存在时读取版本零，不能借此计算新版本。
            if not (path == "services/maintenance_project_operations.py"
                    and len(node.args) == 2 and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == 0):
                yield f"{path}:{node.lineno} direct version calculation"


def test_revision_writes_use_the_shared_transaction_guard():
    assert (APP / STATE).is_file()
    errors = []
    for file in APP.rglob("*.py"):
        errors.extend(_violations(file.relative_to(APP).as_posix(), file.read_bytes()))
    assert not errors, errors


def test_revision_guard_detects_direct_writes_and_new_callers():
    for source in (
        b"state.revision += 1",
        b"state.revision = state.revision + 1",
        b"state.data_version = ops._workbook_data_version(project, version)",
        b"from app.services.maintenance_workbook_state import bump_workbook_revision as bump\n"
        b"bump(db, project_id=project)",
    ):
        assert list(_violations("services/new.py", source)), source
