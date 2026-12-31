"""开发 Compose 离线契约。端口、角色、迁移依赖与临时密钥均不访问 Docker 或数据库。"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parents[1]
CONFIG = (HERE / "compose.yml").read_text(encoding="utf-8")
SECTIONS = dict(re.findall(r"^  ([\w-]+):\n((?:    .*\n|\n)+)", CONFIG.split(
    "\nservices:\n", 1
)[1].split("\nnetworks:", 1)[0], re.M))


class ComposeContract(unittest.TestCase):
    def test_maintenance_speed_switches_reach_only_the_main_application(self):
        web = (HERE / "Dockerfile.web").read_text(encoding="utf-8")
        main, shop = web.split(" AS shop\n", 1)
        for option in (
            "VITE_MAINTENANCE_PAGED_ORDERS", "VITE_MAINTENANCE_LAZY_RECEIPTS",
            "VITE_MAINTENANCE_MERGE_REFRESH", "VITE_MAINTENANCE_WALL_POSITION",
            "VITE_PART_DEFER_SIMILAR",
        ):
            self.assertIn(f"{option}: ${{{option}:-true}}", SECTIONS["web"])
            self.assertIn(f"ARG {option}=true", main.split("RUN npm run build")[0])
            self.assertNotIn(option, shop)
        defaults = {
            "MAINTENANCE_BATCH_RECEIPT_CONFLICTS": "true",
            "MAINTENANCE_WORKBOOK_ROW_COUNTER": "true",
            "MAINTENANCE_BOARD_PRECOMPUTE": "true",
            "MAINTENANCE_BOARD_REFRESH_SECONDS": "5",
            "MAINTENANCE_READ_ACCELERATION": "true",
            "MAINTENANCE_READ_CONCURRENCY": "2",
        }
        for option, default in defaults.items():
            key = f"{option}: ${{{option}:-{default}}}"
            self.assertIn(key, SECTIONS["itsp-api"])
            self.assertEqual(CONFIG.count(key), 1)

    def test_migrations_and_grants_before_traffic(self):
        chain = ("db", "db-prepare", "migrate-itsp", "migrate-shop", "db-check")
        for dependency, service in zip(chain, chain[1:]):
            condition = "service_healthy" if dependency == "db" else "service_completed_successfully"
            self.assertIn(f"      {dependency}:\n        condition: {condition}", SECTIONS[service])
        self.assertIn("sql/00_bootstrap.sql", SECTIONS["db-prepare"])
        for role in ("itsp_app", "shop_app"):
            self.assertIn(r"\password " + role, SECTIONS["db-prepare"])
            self.assertIn("-U " + role, SECTIONS["db-check"])
        for service in ("migrate-itsp", "migrate-shop"):
            self.assertIn("<<: *migration", SECTIONS[service])
        self.assertIn('command: ["alembic", "upgrade", "head"]', CONFIG)
        scripts = re.findall(r"-f ([\w/]+\.sql)", SECTIONS["db-check"])
        self.assertEqual(scripts, ["sql/10_identity.sql", "sql/20_returns.sql",
                                   "sql/90_grants.sql", "database.sql", "sql/95_cycle_cutover.sql"])
        self.assertEqual(len(re.findall(r"(?m)^ +CYCLE_CUTOVER_CONFIRM:", CONFIG)), 1)
        self.assertIn("CYCLE_CUTOVER_CONFIRM:", SECTIONS["db-check"])
        self.assertNotIn("CYCLE_CUTOVER_CONFIRM", (HERE / "stack.sh").read_text(encoding="utf-8"))
        self.assertRegex(SECTIONS["db-check"], r'if \[ "\$\$INSTALL_RETURNS" = true \]; then\s+psql .*20_returns.sql\s+fi')
        self.assertIn("db-check:\n    condition: service_completed_successfully", CONFIG)
        for api in ("itsp-api", "shop-api"):
            self.assertIn("depends_on: *ready", SECTIONS[api])
            self.assertIn(f"{api}:\n        condition: service_healthy", SECTIONS["web"])

    def test_runtime_roles_and_opt_in_workers(self):
        self.assertIn("stop_grace_period: 2m", SECTIONS["stock-listings"])
        shop = CONFIG.split("x-shop: &shop", 1)[1].split("x-ready:", 1)[0]
        for name, runtime in (("itsp", SECTIONS["itsp-api"]), ("shop", shop)):
            self.assertIn(f"postgresql+psycopg://{name}_app:", runtime)
            self.assertIn(f"DEV_{name.upper()}_PASSWORD", runtime)
            self.assertIn("@db:5432/itsp_unified", runtime)
            self.assertIn('UNIFIED_MODE: "true"', runtime)
            self.assertIn("UNIFIED_RETURN_HANDOFFS_ENABLED: ${INSTALL_RETURNS:-false}", runtime)
            self.assertIn(f"./{name}/.env", runtime)
            self.assertNotIn("DEV_PG_PASSWORD", runtime)
        for service in ("shop-worker", "shop-agent", "stock-reconcile",
                        "stock-order-sync", "stock-listings"):
            self.assertIn("<<: *shop", SECTIONS[service])
            self.assertIn("profiles: [", SECTIONS[service])
        self.assertNotRegex(CONFIG, r"(?m)^ +\w+_ENABLED: [\"']?true")

    def test_single_origin_and_build_inputs(self):
        self.assertEqual(CONFIG.count("ports:"), 1)
        self.assertIn('127.0.0.1:${UNIFIED_PORT:-8080}:8080', SECTIONS["web"])
        self.assertIn("internal: true", CONFIG)
        dockerfile = (HERE / "Dockerfile.web").read_text(encoding="utf-8")
        self.assertEqual(dockerfile.count("VITE_UNIFIED_MODE=true"), 2)
        self.assertIn("VITE_BASE=/shop/", dockerfile)
        self.assertIn("COPY --from=itsp /src/dist/ /srv/itsp/", dockerfile)
        self.assertIn("COPY --from=shop /src/dist/ /srv/itsp/shop/", dockerfile)
        self.assertIn("COPY ops/unified/nginx.conf /etc/nginx/conf.d/default.conf", dockerfile)
        ignore = (HERE / "Dockerfile.web.dockerignore").read_text(encoding="utf-8")
        self.assertIn("**/.env*", ignore)
        self.assertIn("!frontend/vendor/**", ignore)

    def test_shop_model_parts_sources_are_in_the_web_context(self):
        ignore = (HERE / "Dockerfile.web.dockerignore").read_text(encoding="utf-8")
        workbench = "shop/frontend/prototypes/model-parts"
        self.assertIn(f"!{workbench}/**", ignore.splitlines())
        for item in ("EmbeddedPage.tsx", "poolServices.ts", "editors.css", "workbench.css",
                     "guide/find.webp", "guide/compose.webp", "guide/export.webp", "guide/manage.webp"):
            self.assertTrue((HERE.parents[1] / workbench / item).is_file(), item)

    def test_return_switch_reaches_both_spa_builds(self):
        flag = "VITE_RETURN_HANDOFFS_ENABLED"
        self.assertIn("args:\n        " + flag + ": ${INSTALL_RETURNS:-false}", SECTIONS["web"])
        dockerfile = (HERE / "Dockerfile.web").read_text(encoding="utf-8")
        for name in ("itsp", "shop"):
            stage = dockerfile.split(f" AS {name}\n", 1)[1].split("\nFROM ", 1)[0]
            before_build = stage.split("RUN npm run build", 1)[0]
            self.assertIn(f"ARG {flag}=false", before_build)
            self.assertIn("ENV " + flag + "=${" + flag + "}", before_build)

    def test_bootstrap_reuses_valid_secrets_and_rejects_duplicates(self):
        bash = shutil.which("bash")
        if os.name == "nt":
            bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
        if not bash or not Path(bash).exists():
            self.skipTest("Bash unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(HERE / "bootstrap.sh", tmp)
            path = Path(tmp) / ".env"

            def initialize():
                return subprocess.run([bash, "bootstrap.sh", "init"], cwd=tmp,
                                      capture_output=True, text=True, timeout=60)

            first = initialize()
            self.assertEqual(first.returncode, 0, first.stderr)
            content = path.read_text(encoding="ascii")
            values = [line.split("=", 1)[1] for line in content.splitlines()]
            self.assertEqual(len(set(values)), 6)
            self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", v) for v in values))
            self.assertFalse(any(v in first.stdout + first.stderr for v in values))
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual(initialize().returncode, 0)
            self.assertEqual(content, path.read_text(encoding="ascii"))
            path.write_text(content.replace(values[0], values[1]), encoding="ascii", newline="\n")
            self.assertNotEqual(initialize().returncode, 0)


if __name__ == "__main__":
    unittest.main()
