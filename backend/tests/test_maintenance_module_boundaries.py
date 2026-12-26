"""Keep local service imports visible while checking startup cycles separately."""

import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path


APP = Path(__file__).resolve().parents[1] / "app"
_STATE_CALLERS = {
    "app.services.maintenance_project_identity",
    "app.services.maintenance_project_catalog",
    "app.services.maintenance_project_assignments",
    "app.services.maintenance_demands",
    "app.services.maintenance_workbook_state",
}

# 包括局部导入与仅用于类型检查的导入。已有循环可拆小或消失，不能扩大，
# 也不能靠拆掉一组来抵消另一组新增的循环。
_KNOWN_CYCLES = (
    {"app.auth", "app.security"},
    {"app.etl.reader", "app.etl.xlsx_stream"},
    {"app.etl.pipeline", "app.services.maintenance_bulk_import",
     "app.services.maintenance_doc_import", "app.services.maintenance_return_receipt_import",
     "app.services.maintenance_source_assignments"},
    {"app.services.maintenance_bad_returns", "app.services.maintenance_consumption_cost",
     "app.services.maintenance_demands", "app.services.maintenance_expense_collection_workbook",
     "app.services.maintenance_project_operations", "app.services.maintenance_quantity_summary",
     "app.services.maintenance_site_return_requirements"},
    {"app.services.maintenance_collection_evidence", "app.services.maintenance_collection_reminders"},
    {"app.services.maintenance_manual_site_issue", "app.services.maintenance_site_issue_facts"},
    {"app.services.maintenance_repair", "app.services.maintenance_return_receipts"},
    {"app.services.presales." + name for name in
     ("answers", "common", "inquiries", "library", "offers", "registration", "visibility")},
    {"app.services.purchase_analytics", "app.services.purchase_analytics_cube"},
)


def _new_cycles(graph, allowed):
    def reachable(start):
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                stack.extend(graph[node] - seen)
        return seen

    reach = {name: reachable(name) for name in graph}
    remaining = set(graph)
    while remaining:
        name = remaining.pop()
        component = {target for target in reach[name] if name in reach[target]}
        remaining.difference_update(component)
        if len(component) > 1 and not any(component <= group for group in allowed):
            yield sorted(component)


def test_existing_cycles_can_shrink_but_not_merge_or_move():
    allowed = [{"a", "b", "c"}]
    graph = {"a": {"b"}, "b": {"a", "c"}, "c": {"d"}, "d": set()}
    assert list(_new_cycles(graph, allowed)) == []
    graph["d"].add("a")
    assert list(_new_cycles(graph, allowed)) == [["a", "b", "c", "d"]]
    graph["a"].clear()
    graph["d"] = {"c"}
    assert list(_new_cycles(graph, allowed)) == [["c", "d"]]


def _imports(node, package, modules, outer=True):
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name, outer
    elif isinstance(node, ast.ImportFrom):
        base = resolve_name("." * node.level + (node.module or ""), package)
        for alias in node.names:
            child = f"{base}.{alias.name}"
            yield child if child in modules else base, outer
    else:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            outer = False
        for child in ast.iter_child_nodes(node):
            type_only = (
                isinstance(node, ast.If)
                and child in node.body
                and ast.unparse(node.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}
            )
            yield from _imports(child, package, modules, outer and not type_only)


def test_relative_and_lazy_imports_keep_their_real_target():
    module = "app.api.maintenance_project_scope"
    tree = ast.parse(
        "from ...api import maintenance_project_scope as scope\n"
        "def f():\n    from app.api.maintenance_project_scope import check\n"
        "if TYPE_CHECKING:\n    import app.api.maintenance_project_scope\n"
    )
    assert list(_imports(tree, "app.services.nested", {module})) == [
        (module, True), (module, False), (module, False),
    ]


def test_services_do_not_gain_http_dependencies_or_startup_cycles():
    paths = {
        ".".join(p.relative_to(APP.parent).with_suffix("").parts).removesuffix(".__init__"): p
        for p in APP.rglob("*.py")
    }
    assert "app.services.maintenance_project_operations" in paths
    reverse = set()
    startup = TopologicalSorter()
    graph = {name: set() for name in paths}
    for name, path in paths.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for target, outer in _imports(tree, package, paths):
            if name in _STATE_CALLERS:
                # A local import would hide the cycle at startup but keep the dependency.
                assert target != "app.services.maintenance_project_operations", name
            if name in {"app.services.maintenance_project_access", "app.services.maintenance_workbook_state"}:
                assert target.split(".")[0] not in {"fastapi", "starlette"}, (name, target)
            if (name == "app.services" or name.startswith("app.services.")) and (
                target == "app.api" or target.startswith("app.api.")
            ):
                reverse.add((name, target))
            if target in paths and target != name:
                graph[name].add(target)
                if outer:
                    startup.add(name, target)
    assert not reverse
    # prepare() raises CycleError with the cycle's module names.
    startup.prepare()
    unexpected = list(_new_cycles(graph, _KNOWN_CYCLES))
    assert not unexpected, unexpected
