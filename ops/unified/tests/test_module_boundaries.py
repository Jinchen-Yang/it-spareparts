"""统一系统拆分边界。只读源文件，CI 不需要载入两个同名的 app 包或安装前端依赖。"""

import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
SHOP = ROOT / "shop/backend"
OPS = ROOT / "ops/unified"
PAGES = ROOT / "frontend/src/pages"
CLIENT = ROOT / "frontend/src/api"
SHOP_PAGES = ROOT / "shop/frontend/src/pages"
PANEL = "maintenance/panel"
LIMIT = 450

# 覆盖统一系统拆分、审查整改的实现和兼容入口。目录内的新模块自动加入。
BOARD = "app/services/maintenance_board/**/*.py"
MASTER = "app/services/maintenance_master/**/*.py"
SPLITS = {
    "app/agent/tools.py": "app/agent/tool_handlers/**/*.py",
    "app/services/agent_files.py": "app/services/agent_file_*.py",
    "app/api/parts.py": "app/api/parts_*.py",
    "app/api/maintenance_boss_board.py": "app/api/maintenance_boss_board_*.py",
    "app/config.py": "app/config_rules/**/*.py",
}
PUBLISH = ("app/xgj/publish_*.py", "app/xgj/listing_state.py")
RECEIPTS = f"{PANEL}/receipts/**/*.ts*"
RECEIPT_ENTRIES = (
    f"{PANEL}/ReturnReceiptBatchEntry", f"{PANEL}/ReturnReceiptBatchMaintenance",
    f"{PANEL}/ReturnReceiptsSection",
)
INVENTORY = "xgjInventory/**/*.ts*"
SEARCH = "partSearch/**/*.ts*"
SOURCES = {
    BACKEND: (
        *SPLITS, *SPLITS.values(),
        "app/main.py", "app/background_tasks.py",
        "app/auth.py", "app/api/unified.py", "app/services/auth_passwords.py",
        "app/services/auth_tokens.py", "app/services/login_transition.py",
        BOARD, MASTER, "app/services/maintenance_boss_board.py",
        "app/services/maintenance_project_master_workbook.py",
        "app/services/maintenance_board_*.py", "app/services/maintenance_read_*.py",
        "app/models/maintenance_board.py", "app/http_access.py", "app/access_audit.py",
        "app/agent/diagnostics.py", "app/request_diagnostics.py", "app/runtime_settings.py",
    ),
    SHOP: (*PUBLISH, "app/main.py", "app/xgj/open_worker.py", "app/api/xgj_review.py", "app/http_access.py",
           "app/api/xgj_inventory.py", "app/api/xgj_inventory_*.py"),
    OPS: (
        "prod/**/*.py", "prod/**/*.sh", "prod/compose.prod.yml", "prod/nginx.prod.conf",
        "prod/Caddyfile.unified", "prod/Dockerfile.web", "backup.py", "restore_daily.py",
        "sql/1[234]_login_transition*.sql",
    ),
    PAGES: (
        SEARCH, "PartSearchPage.tsx", "maintenance/MaintenanceHomePage.tsx",
        "maintenance/useProjectWall.ts", RECEIPTS, *(f"{entry}.tsx" for entry in RECEIPT_ENTRIES),
        f"{PANEL}/ReturnHandoffs.tsx", f"{PANEL}/PartsOrdersTab.tsx",
        f"{PANEL}/panelAccess.ts", f"{PANEL}/useProjectOrders.ts",
        f"{PANEL}/useReceiptDemandPages.tsx",
    ),
    SHOP_PAGES: (INVENTORY, "XgjInventoryPage.tsx"),
    CLIENT: (
        "maintenanceOperations.ts", "maintenance/**/*.ts", "receiptWriteConfig.ts",
        "maintenanceBossBoard.ts", "maintenanceBoard/**/*.ts",
    ),
    PAGES.parent: ("AppShell.tsx", "shell/**/*.ts*", "UnifiedAccess.tsx", "api/unified.ts"),
    SHOP_PAGES.parent: ("App.tsx", "auth/mainSession.ts"),
}


def sources(base, pattern):
    for path in sorted(base.glob(pattern)):
        if "__tests__" in path.parts or path.stem.endswith((".test", ".spec")):
            continue
        if pattern.endswith(".ts*") and path.suffix not in (".ts", ".tsx"):
            continue
        yield path


def python_imports(path, base):
    """同时识别包相对导入、别名和函数内导入。"""
    package = ".".join(path.parent.relative_to(base).parts)
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"


# 仅检查页面中的相对静态导入和转导出。支持换行、类型导入及无绑定导入。
RELATIVE_IMPORT = re.compile(
    r"""^[ \t]*(?:import|export)\s+"""
    r"""(?:(?:type\s+)?(?:[\w$]+\s*,?\s*)?(?:\{[^}]*\}|\*(?:\s+as\s+[\w$]+)?)?\s*from\s*)?"""
    r"""["'](\.{1,2}/[^"'\n]+)["']""",
    re.MULTILINE,
)


class ModuleBoundaries(unittest.TestCase):
    def test_split_sources_stay_within_line_budget(self):
        for base, patterns in SOURCES.items():
            for pattern in patterns:
                with self.subTest(scope=str(base.relative_to(ROOT) / pattern)):
                    paths = list(sources(base, pattern))
                    self.assertTrue(paths, "未匹配源码，请同步更新拆分边界")
                    for path in paths:
                        with self.subTest(file=str(path.relative_to(ROOT))):
                            with path.open(encoding="utf-8") as stream:
                                self.assertLessEqual(sum(1 for _ in stream), LIMIT)

    def forbid_imports(self, base, pattern, *forbidden):
        for path in sources(base, pattern):
            for line, name in python_imports(path, base):
                if any(name == item or name.startswith(item + ".") for item in forbidden):
                    self.fail(f"{path.relative_to(ROOT)}:{line} 反向依赖 {name}")

    def test_extracted_implementations_do_not_import_their_entry_points(self):
        for entry, pattern in SPLITS.items():
            self.forbid_imports(BACKEND, pattern, entry.removesuffix(".py").replace("/", "."))
        self.forbid_imports(BACKEND, SPLITS["app/config.py"], "app.api", "app.services")
        self.forbid_imports(BACKEND, SPLITS["app/services/agent_files.py"], "app.api", "app.agent.tools")

    def test_split_python_modules_have_no_dependency_cycles(self):
        modules = {
            ".".join(path.relative_to(BACKEND).with_suffix("").parts): path
            for pattern in (*SPLITS, *SPLITS.values()) for path in sources(BACKEND, pattern)
        }
        graph = TopologicalSorter()
        for module, path in modules.items():
            for line, name in python_imports(path, BACKEND):
                self.assertFalse(name.endswith(".*"), f"{path.name}:{line} 必须显式导入")
                target = name if name in modules else name.rpartition(".")[0]
                if target in modules:
                    graph.add(module, target)
        graph.prepare()

    def test_board_queries_do_not_depend_on_orchestration(self):
        self.forbid_imports(
            BACKEND, BOARD, "app.api", "app.services.maintenance_boss_board",
            "app.services.maintenance_board_worker", "app.services.maintenance_board_snapshot",
            "app.services.maintenance_read_api", "app.services.maintenance_read_queue",
        )
        self.forbid_imports(
            BACKEND, "app/services/maintenance_board_store.py",
            "app.services.maintenance_board_snapshot", "app.services.maintenance_board_worker",
            "app.services.maintenance_read_api",
        )
        # 工作簿内部 DAG 和兼容入口已有 backend/tests 内的专用测试。
        self.forbid_imports(BACKEND, MASTER, "app.api")

    def test_listing_jobs_do_not_depend_on_entry_points(self):
        self.forbid_imports(SHOP, "app/api/xgj_inventory_*.py", "app.api.xgj_inventory")
        for pattern in PUBLISH:
            self.forbid_imports(SHOP, pattern, "app.api", "app.xgj.open_worker")
        self.forbid_imports(
            SHOP, "app/xgj/publish_queue.py", "app.xgj.publish_actions",
            "app.xgj.publish_review", "app.xgj.publish_fields", "app.xgj.publish_confirmation",
        )
        self.forbid_imports(
            SHOP, "app/xgj/publish_confirmation.py", "app.xgj.publish_actions", "app.xgj.publish_review",
        )

    def test_access_metadata_is_independent_of_business_audit(self):
        for base in (BACKEND, SHOP):
            self.forbid_imports(
                base, "app/http_access.py", "app.api", "app.access_audit", "app.agent", "app.main",
            )

    def test_preflight_does_not_depend_on_switch_or_release(self):
        prod = OPS / "prod"
        self.forbid_imports(prod, "rollback/**/*.py", "release")
        self.forbid_imports(prod, "rollback/plan.py", "rollback.transition", "rollback.__main__")
        self.forbid_imports(
            prod, "rollback/host.py", "rollback.plan", "rollback.transition", "rollback.__main__",
        )
        self.forbid_imports(prod, "release/stack.py", "release.__main__")
        self.forbid_imports(prod, "release/revision.py", "release.stack", "release.__main__")

    def test_page_implementations_do_not_reimport_their_entry_points(self):
        for base, pattern, entries in (
            (PAGES.parent, "shell/**/*.ts*", ("AppShell",)),
            (CLIENT, "maintenanceBoard/**/*.ts", ("maintenanceBossBoard",)),
            (CLIENT, "maintenance/**/*.ts", ("maintenanceOperations",)),
            (SHOP_PAGES, INVENTORY, ("XgjInventoryPage",)),
            (PAGES, SEARCH, ("PartSearchPage",)),
            (PAGES, RECEIPTS, RECEIPT_ENTRIES),
            (PAGES, "maintenance/useProjectWall.ts", ("maintenance/MaintenanceHomePage",)),
            (PAGES, f"{PANEL}/useProjectOrders.ts", (f"{PANEL}/PartsOrdersTab",)),
        ):
            forbidden = {base / entry for entry in entries}
            for path in sources(base, pattern):
                for specifier in RELATIVE_IMPORT.findall(path.read_text(encoding="utf-8")):
                    target = (path.parent / specifier).resolve()
                    if target.suffix in (".ts", ".tsx", ".js", ".jsx"):
                        target = target.with_suffix("")
                    self.assertNotIn(target, forbidden, f"{path.relative_to(ROOT)} 反向导入 {specifier}")


if __name__ == "__main__":
    unittest.main()
