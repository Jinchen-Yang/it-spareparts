"""Offline contracts for the single-entry CI workflow. No Docker or network."""

import os
from pathlib import Path
import re
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.main = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.shop = (WORKFLOWS / "shop-ci.yml").read_text(encoding="utf-8")

    def test_one_event_and_checkout_for_both_apps(self):
        self.assertIn("types: [opened, synchronize, reopened, edited]", self.main)
        self.assertIn('branches: [main, test, "release/**"]', self.main)
        self.assertIn("workflow_dispatch:", self.main)
        self.assertIn("uses: ./.github/workflows/shop-ci.yml", self.main)
        self.assertIn("on:\n  workflow_call:", self.shop)
        self.assertFalse((ROOT / "shop/.github/workflows/ci.yml").exists())
        self.assertEqual(self.main.count("校验 PR 描述中的决策行"), 1)
        self.assertIn("name: 后端测试（pytest + 迁移链验证）", self.main)
        self.assertIn("name: 前端类型检查 + 构建", self.main)
        self.assertIn("scripts/pillow_runtime_guard.py --remove", self.main)
        self.assertIn("fetch-depth: 0", self.main)
        self.assertIn("GIT_ALLOW_PROTOCOL: file", self.main)
        self.assertIn('GIT_CONFIG_KEY_0="url.file://$GITHUB_WORKSPACE.insteadOf"', self.main)
        self.assertIn("test_unified_ci.py", self.main)
        self.assertIn("unittest discover -s ../ops/unified/tests", self.main)
        self.assertIn("RUN_SHOP_IMPORT_SAMPLE: '0'", self.main)

    def test_no_self_hosted_or_checkout_override(self):
        for workflow in (self.main, self.shop):
            self.assertIn("contents: read", workflow)
            self.assertNotRegex(workflow, r"(?m)pull_request_target|self-hosted|secrets:|^\s*ref:")
            self.assertEqual(workflow.count("runs-on:"), workflow.count("runs-on: ubuntu-latest"))
            self.assertEqual(workflow.count("actions/checkout@"), workflow.count("persist-credentials: false"))
            self.assertRegex(workflow, r"node-version: ['\"]?22\b")
        helper = (ROOT / "shop/.github/scripts/ci_postgres.py").read_text(encoding="utf-8")
        self.assertIn('REPOSITORY = "Jinchen-Yang/spareparts-shop"', helper)
        self.assertIn('need(self.repo == REPOSITORY, "unexpected repository")', helper)
        digest = re.search(r'IMAGE_ID = "(sha256:[0-9a-f]{64})"', helper)[1]
        self.assertIn("image: postgres@" + digest, self.shop)

    def test_shop_checks_run_against_shop(self):
        for path in ("shop/backend", "shop/frontend"):
            self.assertIn("working-directory: " + path, self.shop)
        for command in (
            "python3 shop/.github/scripts/test_ci_postgres.py",
            "uv sync --locked --extra dev",
            "uv run --offline python ../../.github/scripts/verify_shop_postgres.py",
            "uv run --offline pytest",
            "npm ci", "npm run typecheck", "npm test -- --maxWorkers=4",
            "npm run build", "npm run api-contract", "git diff --exit-code -- ../docs/api-contract.md",
        ):
            self.assertIn(command, self.shop)
        self.assertIn("shard: [0, 1, 2]", self.shop)
        self.assertIn("needs: [backend-shard, ci-postgres-contract]", self.shop)
        self.assertIn("127.0.0.1::5432", self.shop)
        self.assertIn("TEST_DATABASE_URL:", self.shop)


class DatabaseTests(unittest.TestCase):
    def test_reject_missing_mismatched_or_foreign_databases_before_connect(self):
        from verify_shop_postgres import check_target

        url = "postgresql+psycopg://shop:shop@127.0.0.1:50123/shop_test"
        check_target(url, url, "50123")
        for candidate in ("", url + "?host=other", url.replace("50123", "50122"),
                          url.replace("shop_test", "shop"), url.replace("127.0.0.1", "other")):
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValueError):
                    check_target(candidate, candidate, "50123")
        with self.assertRaises(ValueError):
            check_target(url, "", "50123")
        with self.assertRaises(ValueError):
            check_target(url, url, "")

    def test_verify_connected_database_user_and_major_before_pytest(self):
        from verify_shop_postgres import main

        url = "postgresql+psycopg://shop:shop@127.0.0.1:50123/shop_test"
        env = dict(DATABASE_URL=url, TEST_DATABASE_URL=url, SHOP_SERVICE_PORT="50123")
        driver = MagicMock()
        connection = driver.connect.return_value.__enter__.return_value
        cursor = connection.execute.return_value
        with patch.dict(os.environ, env), patch.dict("sys.modules", psycopg=driver):
            cursor.fetchone.return_value = ("shop_test", "shop", 15)
            main()
            for row in (("other", "shop", 15), ("shop_test", "other", 15), ("shop_test", "shop", 16)):
                cursor.fetchone.return_value = row
                with self.assertRaises(RuntimeError):
                    main()


if __name__ == "__main__":
    unittest.main()
