"""生产定义静态契约，完全离线。运行时模板验证见 test_prod_config_runtime。"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
import unittest
from unittest.mock import Mock

UNIFIED = Path(__file__).resolve().parents[1]
PROD = UNIFIED / "prod"
COMPOSE = (PROD / "compose.prod.yml").read_text(encoding="utf-8")
GATEWAY = (PROD / "nginx.prod.conf").read_text(encoding="utf-8")
CADDY = (PROD / "Caddyfile.unified").read_text(encoding="utf-8")
WEBFILE = (PROD / "Dockerfile.web").read_text(encoding="utf-8")


class ProductionConfig(unittest.TestCase):
    def test_shipped_tags_and_source_context(self):
        tags = re.findall(r"itsp-unified-(?:itsp-backend|shop-backend|web):([^\s]+)", COMPOSE)
        self.assertEqual(tags, ["${RELEASE_SHA:?required}"] * 3)
        self.assertEqual(COMPOSE.count("labels: *revision"), 3)
        self.assertIn("org.opencontainers.image.revision: ${RELEASE_SHA:?required}", COMPOSE)
        self.assertIn("context: ./repo/backend", COMPOSE)
        self.assertIn("context: ./repo/shop/backend", COMPOSE)
        self.assertIn("dockerfile: ops/unified/prod/Dockerfile.web", COMPOSE)
        self.assertNotIn("hotfix1", COMPOSE)
        self.assertNotIn("REDACTED", COMPOSE + CADDY + GATEWAY + WEBFILE)

    def test_build_has_two_apps_and_bounded_context(self):
        exclusions = (PROD / "Dockerfile.web.dockerignore").read_text(encoding="utf-8")
        self.assertEqual(exclusions.splitlines()[0], "**")
        for entry in ("**/.env*", "**/node_modules", "**/*.key", "**/*.pem",
                      "!frontend/vendor/**", "!shop/frontend/prototypes/model-parts/**",
                      "!ops/unified/prod/nginx.prod.conf"):
            self.assertIn(entry, exclusions.splitlines())
        self.assertEqual(WEBFILE.count("VITE_UNIFIED_MODE=true"), 2)
        self.assertIn("VITE_BASE=/shop/", WEBFILE)
        self.assertIn("COPY ops/unified/prod/nginx.prod.conf /etc/nginx/templates/", WEBFILE)

    def test_feature_flags_are_reversible(self):
        sample = (PROD / "prod.env.example").read_text(encoding="utf-8")
        flags = re.findall(r"^((?:MAINTENANCE|VITE)_\w+)=(\w+)$", sample, re.M)
        self.assertEqual(len(flags), 11)
        for name, value in flags:
            self.assertIn(f"{name}: ${{{name}:-{value}}}", COMPOSE)
            if name.startswith("VITE_"):
                self.assertIn(f"ARG {name}={value}", WEBFILE)
        self.assertNotRegex(sample, r"(?m)^(?:.*_PASSWORD|.*_KEY|.*_TOKEN)=")

    def test_postgres_is_upgrade_only(self):
        self.assertIn('test -s \\"$$PGDATA/PG_VERSION\\"', COMPOSE)
        self.assertEqual(COMPOSE.count("create_host_path: false"), 4)
        for folder in ("pgdata", "raw"):
            self.assertRegex(COMPOSE, rf"/{folder}\n\s+target: \S+\n\s+bind:\n\s+create_host_path: false")
        self.assertNotIn("00_bootstrap", COMPOSE)
        self.assertNotIn("95_cycle_cutover", COMPOSE)
        order = ["migrate-itsp:", "migrate-shop:", "db-check:", "FROM unified.cycle_cutover",
                 "sql/10_identity.sql", "sql/90_grants.sql", "-f database.sql",
                 "-U itsp_app", "-U shop_app"]
        positions = [COMPOSE.index(stage) for stage in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("PGOPTIONS: \"-c lock_timeout=5s\"", COMPOSE)

    def test_service_boundaries(self):
        self.assertEqual(COMPOSE.count("ports:"), 1)
        self.assertIn("127.0.0.1:18120:8080", COMPOSE)
        self.assertIn("stop_grace_period: 2m", COMPOSE)
        self.assertIn("restart: unless-stopped", COMPOSE)
        self.assertIn("internal: true", COMPOSE)
        self.assertIn("ENVIRONMENT: prod\n", COMPOSE)
        self.assertIn("APP_ENV: production", COMPOSE)
        self.assertIn('XGJ_AUTO_STOCK_CAP_ENABLED: "false"', COMPOSE)
        self.assertIn("max-size:", COMPOSE)
        self.assertIn("max-file:", COMPOSE)

    def test_forwarding_and_legacy_domain(self):
        self.assertEqual(COMPOSE.count("command: *http-command"), 2)
        self.assertIn("--forwarded-allow-ips=${GATEWAY_IP:?required}", COMPOSE)
        self.assertIn("ipv4_address: ${GATEWAY_IP:?required}", COMPOSE)
        self.assertNotIn("--forwarded-allow-ips=*", COMPOSE)
        self.assertIn("set_real_ip_from ${CADDY_PROXY_IP};", GATEWAY)
        self.assertIn("real_ip_header X-Forwarded-For;", GATEWAY)
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", GATEWAY)
        self.assertIn("proxy_set_header X-Forwarded-Proto https;", GATEWAY)
        self.assertIn("proxy_set_header X-Correlation-ID $request_id;", GATEWAY)
        self.assertNotRegex(GATEWAY.lower(), r"proxy_set_header x-request-id\b")
        self.assertIn("header_up X-Forwarded-For {remote_host}", CADDY)
        self.assertIn("/api/integrations/*", CADDY)
        self.assertIn("/api/cycle-sell/listing-media*", CADDY)
        self.assertIn("redir https://{$PUBLIC_HOST}/shop{uri} 302", CADDY)
        self.assertIn("redir https://{$PUBLIC_HOST}{uri} 302", CADDY)

    def test_production_route_parity(self):
        # 复用既有 test_gateway.py 的全量路由验收，生产只更换边缘和日志配置。
        dev = (UNIFIED / "nginx.conf").read_text(encoding="utf-8")
        routes = GATEWAY[GATEWAY.index("    location "):]
        correlation = "        proxy_set_header X-Correlation-ID $request_id;\n"
        self.assertEqual(routes.count(correlation), 1)
        self.assertEqual(routes.replace(correlation, ""),
                         dev[dev.index("    location "):])
        self.assertIn("proxy_set_header X-Actor-User $gateway_actor;", GATEWAY)
        self.assertIn("proxy_set_header X-Actor-System $gateway_system;", GATEWAY)

    def test_no_request_content_in_logs(self):
        log_format = GATEWAY.split("log_format gateway_summary escape=json", 1)[1].split(";", 1)[0]
        self.assertEqual(set(re.findall(r"\$\w+", log_format)), {
            "$request_id", "$time_iso8601", "$gateway_method", "$gateway_route",
            "$status", "$body_bytes_sent", "$request_time", "$upstream_status",
            "$upstream_response_time",
        })
        self.assertIn("access_log /dev/stdout gateway_summary;", GATEWAY)
        self.assertIn("access_log /dev/stderr gateway_summary if=$gateway_failure;", GATEWAY)
        self.assertIn("--no-access-log", COMPOSE)


class MigrationPreconditions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = spec_from_file_location("production_migration", PROD / "migrate.py")
        cls.module = module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    @staticmethod
    def database(database="itsp_unified", cutovers=1, heads=("installed",)):
        results = [Mock(), Mock(), Mock()]
        results[0].scalar_one.return_value = database
        results[1].scalar_one.return_value = cutovers
        results[2].scalars.return_value.all.return_value = list(heads)
        conn = Mock()
        conn.exec_driver_sql.side_effect = results
        return conn

    def test_preflight_fails_closed(self):
        for invalid in ({"database": "old"}, {"cutovers": 0}, {"heads": ()},
                        {"heads": ("a", "b")}):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.module.installed_revision(self.database(**invalid), "public")

    def test_correct_version_table(self):
        for schema in ("public", "shop"):
            connection = self.database()
            self.assertEqual(self.module.installed_revision(connection, schema), "installed")
            connection.exec_driver_sql.assert_called_with(
                f"SELECT version_num FROM {schema}.alembic_version"
            )
