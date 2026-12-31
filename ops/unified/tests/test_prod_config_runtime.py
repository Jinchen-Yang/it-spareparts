"""显式启用的 Docker 离线验收，使用合成参数及无外网临时容器。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROD = Path(__file__).resolve().parents[1] / "prod"
with patch.object(sys, "path", [str(PROD), *sys.path]):
    from release.revision import Revision
    from release.stack import Stack
    from rollback.host import Host
ENABLED = os.getenv("RUN_PROD_CONFIG_RUNTIME") == "1"
REVISION = "abc12345" * 5
NGINX = "nginx:1.27-alpine@sha256:62223d644fa234c3a1cc785ee14242ec47a77364226f1c811d2f669f96dc2ac8"


@unittest.skipUnless(ENABLED, "Set RUN_PROD_CONFIG_RUNTIME=1 on a Docker test host")
class ProductionRuntime(unittest.TestCase):
    def test_inspect_standby_without_healthcheck_or_compose_labels(self):
        cid = subprocess.check_output(
            ["docker", "create", "--network", "none", "--pull=never", NGINX],
            text=True, timeout=30,
        ).strip()
        self.assertRegex(cid, r"^[0-9a-f]{64}$")
        try:
            item = Host(PROD, PROD / "Caddyfile.unified").inspect(cid)
            self.assertEqual((item.id, item.health, item.service), (cid, "", ""))
            self.assertTrue(item.stopped)
            self.assertFalse(item.transient)
        finally:
            subprocess.run(["docker", "rm", "-v", cid], check=True, timeout=30, capture_output=True)

    def render(self, migrate=False, revision=REVISION):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for name in ("env/itsp", "env/shop", "env/nocodb-bridge",
                         "shared/data/itsp", "shared/data/shop"):
                path = base / f"{name}.env"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            (base / "compose.prod.yml").write_bytes((PROD / "compose.prod.yml").read_bytes())
            compose = ["docker", "compose", "-f", "compose.prod.yml"]
            if migrate:
                compose.extend(["--profile", "migrate"])
            sample = (PROD / "prod.env.example").read_text(encoding="utf-8")
            env = {key: value for key, value in os.environ.items() if key in ("PATH", "HOME")}
            env.update(line.split("=", 1) for line in sample.splitlines()
                       if line and not line.startswith("#"))
            env.update(
                PROD_DATA_ROOT="/srv/example-data", INGRESS_NETWORK="fixture-ingress",
                NOCODB_FRONT_NETWORK="fixture-front", NOCODB_DATA_NETWORK="fixture-data",
                RELEASE_SHA=revision, GATEWAY_IP="192.0.2.40", PRIVATE_SUBNET="192.0.2.0/24",
                ENTRY_SUBNET="198.51.100.0/24", EGRESS_SUBNET="203.0.113.0/24",
                CADDY_PROXY_IP="172.16.1.1", PROD_PG_PASSWORD="fixture-installer",
                PROD_ITSP_PASSWORD="fixture-main", PROD_SHOP_PASSWORD="fixture-shop",
                PROD_DISABLED_PASSWORD="fixture-disabled", SECRET_KEY="fixture-signing",
                MAINTENANCE_MANIFEST_ACTIVE_HMAC_KEY="fixture-manifest",
            )
            result = subprocess.run(
                [*compose, "config", "--format", "json"], cwd=base, timeout=30,
                capture_output=True, env=env, text=True,
            )
            if not revision:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RELEASE_SHA", result.stderr)
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            if not migrate:
                (base / "env/.env").write_text(
                    "PUBLIC_HOST=example.org\nSHOP_HOST=shop.example.org\n", encoding="utf-8",
                )
                stack = Stack(base, Revision("release-test", revision, "b" * 40))
                with patch.dict(os.environ, env, clear=True):
                    stack.definitions()
                self.assertEqual(stack.pgdata, "/srv/example-data/pgdata")
            return json.loads(result.stdout)["services"]

    def test_release_and_service_roles(self):
        self.render(revision="")
        runtime = self.render()
        workers = {"stock-listings", "shop-worker", "shop-agent", "nocodb-bridge"}
        built = {"web", "itsp-api", "shop-api"}
        self.assertEqual(set(runtime), built | workers | {"db", "shop-collab", "shared-api"})
        for name, service in runtime.items():
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertEqual(service["logging"]["driver"], "json-file")
            self.assertNotIn("fixture-installer", json.dumps(service))
            if name in workers | built:
                self.assertTrue(service["image"].endswith(f":{REVISION}"))
            if name in built:
                labels = service["build"]["labels"]
                self.assertEqual(labels["org.opencontainers.image.revision"], REVISION)
            if name in workers:
                self.assertEqual(service["image"], runtime["shop-api"]["image"])
                self.assertIn("shop-api", service["depends_on"])
            if name in workers | {"shop-api"}:
                self.assertNotIn("fixture-main", json.dumps(service))
                self.assertIn("fixture-shop", service["environment"]["DATABASE_URL"])
            if name in {"itsp-api", "shop-api"}:
                self.assertEqual(service["depends_on"]["db"]["condition"], "service_healthy")
                self.assertIn("--forwarded-allow-ips=192.0.2.40", service["command"])
        self.assertNotIn("fixture-shop", json.dumps(runtime["itsp-api"]))
        self.assertEqual(runtime["web"]["networks"]["private"]["ipv4_address"], "192.0.2.40")
        self.assertIn(runtime["stock-listings"]["stop_grace_period"], ("2m", "2m0s", "120s"))

    def test_profile_dependencies_and_installer(self):
        services = self.render(migrate=True)
        self.assertEqual(set(services) - set(self.render()), {"migrate-itsp", "migrate-shop", "db-check"})
        for name, schema in (("migrate-itsp", "public"), ("migrate-shop", "shop")):
            job = services[name]
            self.assertEqual(job["command"], [schema])
            self.assertIn("fixture-installer", job["environment"]["DATABASE_URL"])
            self.assertEqual(set(job["networks"]), {"private"})
        for current, previous in (("migrate-shop", "migrate-itsp"), ("db-check", "migrate-shop")):
            condition = services[current]["depends_on"][previous]["condition"]
            self.assertEqual(condition, "service_completed_successfully")

    def test_task_gates_applied_to_runtime_only(self):
        workers = {
            "shop-worker": "app.worker",
            "shop-agent": "app.agents.worker",
            "stock-listings": "app.xgj.open_worker",
            "nocodb-bridge": "app.nocodb_worker",
        }
        for name, service in self.render(migrate=True).items():
            pin = service.get("environment", {}).get("ITSP_TASK_RELEASE")
            mounts = {item["target"]: item for item in service.get("volumes", [])}
            if name not in workers and name not in ("shop-api", "itsp-api"):
                self.assertIsNone(pin)
                self.assertNotIn("/run/itsp-tasks", mounts)
                continue
            self.assertEqual(pin, REVISION)
            for target in ("/run/itsp-tasks", "/app/worker_gate.py"):
                self.assertTrue(mounts[target]["read_only"])
                self.assertEqual(mounts[target]["type"], "bind")
            if name in workers:
                self.assertEqual(service["command"], [
                    "python", "-B", "/app/worker_gate.py", "python", "-m", workers[name],
                ])
            if name != "nocodb-bridge":
                self.assertEqual(service["entrypoint"], ["python", "-B", "/etc/itsp-shared.py", "entry"])
                shared = mounts["/etc/itsp-shared.py"]
                base = Path(mounts["/run/itsp-tasks"]["source"]).parents[1]
                self.assertEqual(shared["source"], str(base / "repo/ops/unified/shared.py"))
                self.assertEqual(shared["type"], "bind")
                self.assertTrue(shared["read_only"])
            else:
                self.assertNotIn("/etc/itsp-shared.py", mounts)

    def run_gateway(self, template, requests, edge_ip):
        # 容器只访问自身环回。以 stdin 传入配置，兼容远程 Docker 引擎。
        script = """mkdir -p /etc/nginx/templates
cat > /etc/nginx/templates/default.conf.template <<'END_TEMPLATE'
""" + template + """END_TEMPLATE
/docker-entrypoint.sh nginx -t
nginx
""" + requests + """
nginx -s quit
"""
        result = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--pull=never", "-i",
             "--entrypoint", "/bin/sh", "-e", f"CADDY_PROXY_IP={edge_ip}",
             "-e", "NGINX_ENVSUBST_FILTER=^CADDY_PROXY_IP$", NGINX, "-eu", "-s"],
            input=script, capture_output=True, timeout=30, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_nginx_config_and_redaction(self):
        template = (PROD / "nginx.prod.conf").read_text(encoding="utf-8")
        requests = """
wget -qO /dev/null http://127.0.0.1:8080/healthz
if wget -qO /dev/null --header='Authorization: Bearer sample-token' \\
    'http://127.0.0.1:8080/assets/private-name?key=private-value'; then
    exit 1
fi
"""
        result = self.run_gateway(template, requests, "192.0.2.2")
        for marker in ("private-value", "private-name", "sample-token"):
            self.assertNotIn(marker, result.stdout + result.stderr)
        logs = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        errors = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
        self.assertEqual([row["status"] for row in logs], [200, 404])
        self.assertEqual(errors, [logs[-1]])

    def test_gateway_only_trusts_the_configured_edge(self):
        template = (PROD / "nginx.prod.conf").read_text(encoding="utf-8")
        template = template.replace("itsp-api:8000", "127.0.0.1:9080") + r"""
server {
    listen 127.0.0.1:9080;
    access_log off;
    return 200 "seen=$http_x_forwarded_for,$http_x_forwarded_proto,$http_x_request_id,$http_x_correlation_id\n";
}
"""
        requests = r"""
wget -qO- --header="X-Forwarded-For: 192.0.2.4" --header="X-Forwarded-Proto: http" \
    --header="X-Request-ID: business-id" --header="X-Correlation-ID: external" \
    http://127.0.0.1:8080/api/check
"""
        for proxy, expected in (("127.0.0.1", "192.0.2.4"), ("192.0.2.2", "127.0.0.1")):
            with self.subTest(proxy=proxy):
                result = self.run_gateway(template, requests, proxy)
                log, = [json.loads(row) for row in result.stdout.splitlines() if row.startswith("{")]
                self.assertRegex(log["id"], "^[a-f0-9]{32}$")
                self.assertIn(f"seen={expected},https,business-id,{log['id']}", result.stdout)
