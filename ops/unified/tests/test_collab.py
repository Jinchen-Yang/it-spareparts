"""离线回归原生协作表的入口、会话隔离和投影边界，不连接 Docker。"""

import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
DEPLOY = HERE.parents[1] / "shop" / "deploy"


def read(path):
    return path.read_text(encoding="utf-8")


def mapped_cookie(conf, value):
    """复核实际 Nginx map 中的正则、捕获组及重复 Cookie 拒绝规则。"""
    for source, target in [
        ("http_cookie", "without_unified"),
        ("without_unified", "native_cookie"),
    ]:
        block = conf.split(f"map ${source} ${target} {{\n", 1)[1].split("\n}", 1)[0]
        for pattern, replacement in re.findall(r'"~\*([^"]+)" (.*);', block):
            found = re.search(pattern, value, re.I)
            if found:
                value = re.sub(r"\$(\d)", lambda m: found[int(m[1])], replacement.strip('"'))
                break
        else:
            assert f"default ${source};" in block
    return value


class CollabContract(unittest.TestCase):
    def test_old_native_paths_are_kept_behind_both_admin_checks(self):
        old = read(DEPLOY / "nginx.production.conf")
        inner = read(HERE / "collab.conf")
        outer = read(HERE / "nginx.conf")
        match = next(line for line in old.splitlines() if "location ~*" in line)
        for conf, check in ((outer, "_shop_admin"), (inner, "_nocodb_access")):
            self.assertIn(match, conf)
            location = conf.split(match)[1].split("\n    }")[0]
            self.assertIn(f"auth_request /{check};", location)
            self.assertIn(f"location = /{check} {{\n        internal;", conf)
        self.assertIn("shop-collab:8080", outer)
        self.assertIn("listen 8080;", inner)
        self.assertIn("return 302 /nc;", inner)
        self.assertIn("location / { return 404; }", inner)
        self.assertIn("proxy_pass http://$shop_api/api/nocodb/access;", inner)
        self.assertIn("proxy_pass $nocodb_upstream$request_uri;", inner)
        self.assertIn("proxy_set_header Upgrade $http_upgrade;", inner)
        self.assertIn("proxy_set_header X-Forwarded-Proto $collab_proto;", inner)
        self.assertNotIn("proxy_set_header Authorization", inner)
        self.assertIn("error_log /dev/null;", inner)

    def test_native_editor_cookie_survives_but_main_session_does_not(self):
        conf = read(HERE / "collab.conf")
        self.assertIn("proxy_set_header Cookie $native_cookie;", conf)
        self.assertIn('proxy_set_header Cookie "itsp_shop_sid=$cookie_itsp_shop_sid";', conf)
        session = "itsp_shop_sid=sid"
        for raw, expected in [
            ("", ""), (session, ""), ("native=1; lang=zh", "native=1; lang=zh"),
            (session + "; native=1; lang=zh", "native=1; lang=zh"),
            ("native=1; " + session + "; lang=zh", "native=1; lang=zh"),
            ("native=1;" + session, "native=1"),
            ("x_itsp_shop_sid=1; " + session, "x_itsp_shop_sid=1"),
            (session + "; native=1; " + session, ""),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(mapped_cookie(conf, raw), expected)

    def test_private_proxy_does_not_publish_or_receive_db_secrets(self):
        overlay = read(HERE / "collab.yml")
        self.assertNotIn("ports:", overlay)
        self.assertNotIn("DATABASE_URL", overlay)
        self.assertIn("networks: [private, nocodb-frontend]", overlay)
        self.assertIn("./collab.conf:/etc/nginx/conf.d/default.conf:ro", overlay)
        self.assertIn("environment: &bridge-env\n    NOCODB_BRIDGE_ACTOR_ID:", overlay)
        for service in ("itsp-api", "shop-worker", "shop-agent",
                        "stock-reconcile", "stock-order-sync", "stock-listings"):
            self.assertIn(f"  {service}: *bridge-identity", overlay)
        self.assertNotIn("shop-collab:", read(HERE / "compose.yml"))

    def test_mapping_is_explicit_and_only_the_shop_api_receives_it(self):
        overlay = read(HERE / "collab.yml")
        self.assertIn('  shop-api:\n    environment:\n      <<: *bridge-env\n'
                      '      NOCODB_NATIVE_USERS: "${NOCODB_NATIVE_USERS:-}"', overlay)
        self.assertEqual(overlay.count("NOCODB_NATIVE_USERS:"), 2)
        self.assertNotIn("8081", overlay)

    def test_identity_switch_checks_original_api_socket_and_download_paths(self):
        conf = read(HERE / "collab.conf")
        block = conf.split("map $uri $native_route_check {\n")[1].split("\n}")[0]
        routes = re.findall(r'^\s*~\*(\S+) (.*);$', block, re.M)
        self.assertIn('default "";', block)
        for path, required in [
            ("/api/v2/tables/T/records", True), ("/api/v1/auth/user/me", True),
            ("/api/v3/data/S/T/records", True), ("/socket.io/", True),
            ("/download/image", True), ("/dl/x", True), ("/dltemp/x", True),
            ("/data/x", True), ("/api/v1/auth/user/signin/other", True),
            ("/api/v1/auth/user/signout", False), ("/api/v1/auth/user/signin", False),
            ("/api/v1/auth/token/refresh", False), ("/api/v1/auth/user/refresh-token", False),
            ("/nc/base", False), ("/_nuxt/a.js", False), ("/signin", False),
        ]:
            with self.subTest(path=path):
                result = next((value for pattern, value in routes
                               if re.search(pattern, path, re.I)), '""')
                self.assertEqual(result, "$native_credential" if required else '""')
        self.assertIn('map "$http_xc_auth$cookie_nc_token" $native_credential {\n'
                      '    "" "";\n    default 1;\n}', conf)
        self.assertIn("set $native_check $native_route_check;\n        auth_request /_nocodb_access;", conf)
        auth = conf.split("location = /_nocodb_access {")[1].split("\n    }")[0]
        self.assertIn("proxy_pass_request_headers off;", auth)
        self.assertIn("proxy_set_header X-Native-Check $native_check;", auth)
        for header, variable, source in [
            ("Auth", "checked_native_auth", "http_xc_auth"),
            ("Cookie", "checked_native_cookie", "cookie_nc_token"),
        ]:
            self.assertIn(f"proxy_set_header X-Native-{header} ${variable};", auth)
            self.assertIn(f'map $native_check ${variable} {{\n    default "";\n    1 ${source};', conf)
        self.assertIn("error_page 401 = @nocodb_login;", conf)
        self.assertIn("error_page 403 = @nocodb_forbidden;", conf)
        self.assertIn("return 403 ", conf)

    def test_private_identity_query_only_forwards_exact_native_credentials(self):
        conf = read(HERE / "collab.conf")
        server = conf.split("listen 8081;")[1]
        self.assertEqual(server.count("proxy_pass "), 1)
        for directive in (
            "location = /api/v1/auth/user/me {", "if ($request_method != GET) { return 405; }",
            "proxy_pass $nocodb_upstream/api/v1/auth/user/me;",
            "proxy_pass_request_headers off;", "proxy_pass_request_body off;",
            'proxy_set_header Content-Length "";', "proxy_set_header xc-auth $http_xc_auth;",
            "proxy_set_header Cookie $identity_cookie;", "proxy_hide_header Set-Cookie;",
            "proxy_buffering off;", "proxy_request_buffering off;", "access_log off;",
            "error_log /dev/null;", "location / { return 404; }",
        ):
            self.assertIn(directive, server)
        self.assertIn('map $cookie_nc_token $identity_cookie {\n    "" "";\n'
                      '    default "nc_token=$cookie_nc_token";', conf)
        for forbidden in ("$http_cookie", "$request_uri", "itsp_shop_sid", "refresh_token"):
            self.assertNotIn(forbidden, server)

    def test_native_stack_uses_pinned_version_and_only_bridge_can_reach_core(self):
        original = read(DEPLOY / "nocodb" / "compose.yml")
        overlay = read(HERE / "collab-native.yml")
        self.assertIn("image: nocodb/nocodb:2026.09.1@sha256:", original)
        self.assertIn("networks: [data, frontend]", original)
        self.assertIn("networks: [data, shop]", original)
        self.assertIn("ports: !reset []", overlay)
        init = read(HERE / "collab-init.yml")
        self.assertIn('ports: !override ["127.0.0.1:28287:8080"]', init)
        self.assertNotIn("nocodb-db:", init)
        self.assertIn("必须是指定 NocoDB 容器的本机回环映射端口",
                      read(DEPLOY / "nocodb" / "bootstrap-native.py"))
        self.assertNotIn("image: nocodb/", overlay)
        self.assertNotIn("NOCODB_PROJECTION_DATABASE_URL", overlay.split("  nocodb-bridge:")[0])
        self.assertIn("postgresql+psycopg://shop_app:", overlay)
        self.assertIn('UNIFIED_MODE: "true"', overlay)
        self.assertIn("name: itsp-unified-dev_private", overlay)
        self.assertIn("name: itsp-unified-collab-dev_frontend", overlay)
        self.assertIn("name: itsp-unified-collab-dev_frontend", read(HERE / "collab.yml"))


if __name__ == "__main__":
    unittest.main()
