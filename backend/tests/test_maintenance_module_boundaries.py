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
# Shrink these baselines as callers migrate. A new reverse edge must fail.
_KNOWN_API_IMPORTS = {
    ("app.services.maintenance_repair_orders", "app.api.maintenance_project_scope"),
    ("app.services.maintenance_row_workbench", "app.api.maintenance_project_scope"),
    ("app.services.repair_order_sources", "app.api.maintenance_project_scope"),
}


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
    for name, path in paths.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for target, outer in _imports(tree, package, paths):
            if name in _STATE_CALLERS:
                # A local import would hide the cycle at startup but keep the dependency.
                assert target != "app.services.maintenance_project_operations", name
            if (name == "app.services" or name.startswith("app.services.")) and (
                target == "app.api" or target.startswith("app.api.")
            ):
                reverse.add((name, target))
            if outer and target in paths and target != name:
                startup.add(name, target)
    assert reverse == _KNOWN_API_IMPORTS
    # prepare() raises CycleError with the cycle's module names.
    startup.prepare()
