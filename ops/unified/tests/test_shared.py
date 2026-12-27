"""Offline checks for the isolated cross-service TLS overlay."""

import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("shared", ROOT / "shared.py")
shared = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(shared)


class SharedContract(unittest.TestCase):
    def test_write_paths_opt_in_independently(self):
        disabled = {"CYCLE_SELL_TOKEN_SHA256": "s",
                    "PN_MASTER_WRITE_THROUGH": "false"}
        shared.configure(disabled)
        self.assertEqual(disabled, {"PN_MASTER_WRITE_THROUGH": "false"})
        enabled = {"SHARED_CYCLE": "true", "SHARED_NOTIFY": "true",
                   "CYCLE_SELL_TOKEN_SHA256": "s"}
        shared.configure(enabled)
        self.assertNotIn("CYCLE_SELL_CALLBACK_TOKEN_SHA256", enabled)
        self.assertEqual(enabled["CYCLE_SELL_TOKEN_SHA256"], "s")
        for key in ("SHOP_CYCLE_SELL_ENABLED", "SHOP_CATALOG_SYNC_ENABLED", "CATALOG_SYNC_ENABLED"):
            self.assertEqual(enabled[key], "true")
        old = {"CATALOG_SYNC_ENABLED": "true", "CYCLE_SELL_CALLBACK_TOKEN_SHA256": "old"}
        original = old.copy()
        shared.configure(old)
        self.assertEqual(old, original)

    def test_private_tls_routes_and_consumers(self):
        config = (ROOT / "shared.yml").read_text(encoding="utf-8")
        nginx = (ROOT / "shared.conf").read_text(encoding="utf-8")
        self.assertNotIn("ports:", config)
        self.assertIn("listen 8443 ssl", nginx)
        self.assertIn("return 404", nginx)
        self.assertIn("proxy_next_upstream off", nginx)
        self.assertIn("proxy_set_header Cookie", nginx)
        for service in ("shop-api", "itsp-api", "shop-worker", "shop-agent",
                        "stock-reconcile", "stock-order-sync", "stock-listings"):
            self.assertIn(f"  {service}:", config)
        for endpoint in ("catalog/parts/sync", "cycle/sell-intents", "gallery/",
                         "model-parts/v1/stock", "resale/", "pn-master/", "model-parts/",
                         "requeue", "mark-sold", "revert-sold"):
            self.assertIn(endpoint, nginx)
        self.assertNotIn("verify=False", (ROOT / "shared.py").read_text(encoding="utf-8"))

    def test_paired_credentials_and_host_validation(self):
        env = os.environ.copy()
        if os.name == "nt":
            env["PATH"] = str(Path(os.environ["ProgramFiles"]) / "Git/usr/bin") + os.pathsep + env["PATH"]
        if not shutil.which("openssl", path=env["PATH"]):
            self.skipTest("OpenSSL unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(ROOT / "shared.py", tmp)
            directory = Path(tmp) / "shared/data"

            def init():
                return subprocess.run([sys.executable, "shared.py", "init"], env=env,
                                      cwd=tmp, capture_output=True, text=True, timeout=30)

            first = init()
            self.assertEqual(first.returncode, 0, first.stderr)

            def read(name):
                data = (directory / f"{name}.env").read_text(encoding="ascii")
                return dict(line.split("=", 1) for line in data.splitlines())

            shop, main = read("shop"), read("itsp")
            self.assertEqual(shop["ITSP_CATALOG_TOKEN"], shop["PRICE_REFERENCE_TOKEN"])
            self.assertIn("/v3/catalog", shop["MODEL_PARTS_ITSP_CATALOG_URL"])
            for key, value in (main | shop).items():
                if key.endswith(("_URL", "_BASE_URL")):
                    self.assertTrue(value.startswith("https://shared-api:8443"))
                self.assertFalse(key.endswith("_ENABLED"))
            secrets = set()
            for sender, target, pairs in (
                (main, shop, [
                    ("SHOP_GALLERY_TOKEN", "GALLERY_INTEGRATION_TOKEN_SHA256"),
                    ("MODEL_PARTS_SHOP_STOCK_TOKEN", "MODEL_PARTS_STOCK_TOKEN_SHA256"),
                    ("SHOP_CATALOG_SYNC_TOKEN", "CATALOG_SYNC_TOKEN_SHA256"),
                    ("SHOP_CYCLE_SELL_TOKEN", "CYCLE_SELL_TOKEN_SHA256"),
                ]),
                (shop, main, [
                    ("ITSP_CATALOG_TOKEN", "RESALE_CATALOG_TOKEN_SHA256"),
                    ("ITSP_PN_MASTER_TOKEN", "PN_MASTER_INTEGRATION_TOKEN_SHA256"),
                    ("MODEL_PARTS_ITSP_CATALOG_TOKEN", "MODEL_PARTS_CATALOG_TOKEN_SHA256"),
                    ("SHARED_RECEIPTS_TOKEN", "RESALE_EXPORT_TOKEN_SHA256"),
                ]),
            ):
                for clear, digest in pairs:
                    token = sender[clear]
                    self.assertEqual(hashlib.sha256(token.encode()).hexdigest(), target[digest])
                    self.assertNotIn(token, secrets)
                    self.assertNotIn(token, first.stdout + first.stderr)
                    secrets.add(token)
            self.assertFalse((directory / "ca.key").exists())
            self.assertEqual(init().returncode, 0)
            self.assertEqual(shop, read("shop"))
            self.assertEqual(main, read("itsp"))
            if os.name != "nt":
                self.assertEqual((directory / "shop.env").stat().st_mode & 0o077, 0)
            (directory / "shop.env").write_text("BAD=1\n", encoding="ascii")
            self.assertNotEqual(init().returncode, 0)
            self.assertEqual(main, read("itsp"))


if __name__ == "__main__":
    unittest.main()
