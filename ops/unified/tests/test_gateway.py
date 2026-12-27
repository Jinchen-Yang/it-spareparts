"""离线检查统一入口的路由契约。只读本地配置，无需 Docker 或网络。"""

import json
import re
import unittest
from pathlib import Path


CONFIG = Path(__file__).resolve().parents[1] / "nginx.conf"
SHOP_CONFIG = CONFIG.parents[2] / "shop/deploy/nginx.production.conf"


def route(conf, path):
    # 只解析当前配置的一级 location，精确匹配优先于正则和普通前缀。
    entries = re.findall(
        r'^    location (?:(=|~\*?) )?("[^"]+"|\S+) \{\n(.*?)^    \}',
        conf, re.M | re.S,
    )
    for kind, pattern, body in entries:
        if kind == "=" and path == pattern:
            return body
    for kind, pattern, body in entries:
        if pattern.startswith('"'):
            pattern = pattern[1:-1].replace(r"\\", "\\")
        if kind.startswith("~") and re.search(pattern, path, re.I if kind == "~*" else 0):
            return body
    prefixes = [(pattern, body) for kind, pattern, body in entries
                if not kind and path.startswith(pattern)]
    return max(prefixes, key=lambda item: len(item[0]))[1]


class GatewayContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conf = CONFIG.read_text(encoding="utf-8")

    def expect(self, marker, *paths):
        for path in paths:
            with self.subTest(path=path):
                self.assertIn(marker, route(self.conf, path))

    def test_spas_and_bookmarks(self):
        self.assertIn("listen 8080;", self.conf)
        self.assertIn("root /srv/itsp;", self.conf)
        self.expect("/index.html", "/", "/accounts", "/model-parts", "/chat", "/import")
        self.expect("/shop/index.html", "/shop/", "/shop/pn/a", "/shop/model-parts",
                    "/shop/m/capture", "/shop/warehouse")
        self.expect("=404", "/assets/missing.js", "/shop/assets/missing.js",
                    "/index.html", "/shop/index.html", "/manual.html")
        self.expect("return 308 /shop/$is_args$args;", "/shop")
        self.expect("return 302 /shop$request_uri;", "/pn/42", "/m/pn/42/photos",
                    "/m/capture", "/catalog-tasks", "/imports", "/xgj-inventory")

    def test_apps_and_integrations(self):
        self.expect("proxy_pass http://$itsp_api;", "/api/auth/login", "/api/unified/me",
                    "/api/agent/chat/stream", "/api/accounts", "/health", "/health/db",
                    "/api/integrations/pn-master/parts", "/api/integrations/resale/parts/list",
                    "/api/integrations/model-parts/v3/catalog", "/api/integrations/cycle/requeue",
                    "/api/integrations/cycle/mark-sold", "/api/integrations/cycle/revert-sold")
        self.expect("proxy_pass http://$shop_api;", "/shop/api/auth/me", "/shop/api/users",
                    "/shop/api/agent-runs/a", "/shop/api/uploads/sign", "/shop/api/ready",
                    "/api/nocodb/images/id", "/api/integrations/gallery/parts/5/images",
                    "/api/integrations/catalog/parts/sync", "/api/integrations/model-parts/v1/stock",
                    "/api/integrations/cycle/sell-intents")
        self.expect("rewrite ^/shop", "/shop/api/users", "/shop/api/integrations/xgj/orders")
        self.assertNotIn("rewrite", route(self.conf, "/api/integrations/cycle/sell-intents"))

    def test_shop_redirects_keep_prefix_and_signed_urls_keep_origin(self):
        # FastAPI 在 /pn/ 多出的斜线处返回 307，Location 可能含当前域和开发端口。
        location = route(self.conf, "/shop/api/pn/")
        rules = re.findall(r"^\s*proxy_redirect (\S+) (\S+);", location, re.M)
        self.assertTrue(rules)
        host = "portal.test:8080"

        def redirect(value):
            for source, target in rules:
                source = source.replace("$http_host", host)
                if value.startswith(source):
                    return target + value[len(source):]
            return value

        path = "/api/pn?q=A%2FB&grade=bad"
        for origin in ("", f"http://{host}", f"https://{host}", "http://shop-api:8000"):
            self.assertEqual(redirect(origin + path), "/shop" + path)
        for url in ("https://oss.test/api/pn?Signature=abc%2F123", "/shop/api/pn",
                    "https://portal.test:8080.example/api/pn", "/apiary"):
            self.assertEqual(redirect(url), url)
        self.assertNotIn("proxy_redirect", route(self.conf, "/api/pn"))

    def test_legacy_health_and_listing_links(self):
        self.expect("return 200", "/healthz")
        self.expect("proxy_pass http://$shop_api;", "/api/ready", "/api/health",
                    "/api/cycle-sell/listing-media", "/api/cycle-sell/listing-media/dir/photo.jpg",
                    "/api/cycle-sell/inventory/images", "/api/cycle-sell/inventory/images/id")
        self.expect("proxy_pass http://$itsp_api;", "/api/healthcheck", "/api/ready-state",
                    "/api/cycle-sell/inventory/images2", "/api/cycle-sell/listing-media-extra")

    def test_collaboration_and_account_boundaries(self):
        self.expect("proxy_pass http://$collab;", "/admin", "/admin/users", "/account")
        self.expect("try_files $uri /index.html;", "/accounts", "/accounts/roles", "/administer")
        self.expect("proxy_pass http://$itsp_api;", "/api/accounts", "/api/accounts/active")
        self.expect("try_files $uri /shop/index.html;", "/shop/accounts")

    def test_orders_and_streams(self):
        for path in ("/api/integrations/xgj/orders", "/shop/api/integrations/xgj/orders"):
            block = route(self.conf, path)
            for directive in ("client_max_body_size 16k;", "proxy_read_timeout 3s;",
                              "proxy_pass http://$shop_api;"):
                self.assertIn(directive, block)
            self.assertNotIn("return 30", block)
        self.expect("proxy_buffering off;", "/api/agent/chat/stream")
        for directive in ("access_log off;", "error_log /dev/null;", "client_max_body_size 101m;",
                          "proxy_read_timeout 600s;", "proxy_next_upstream off;"):
            self.assertIn(directive, self.conf)

    def test_collaboration_keeps_native_routes_and_admin_gate(self):
        native = SHOP_CONFIG.read_text(encoding="utf-8")
        matcher = next(line.strip() for line in native.splitlines() if "location ~*" in line)
        self.assertIn(matcher, self.conf)
        self.assertIn("auth_request /_nocodb_access;", native)
        for marker in ("proxy_pass http://$collab;", "auth_request /_shop_admin;",
                       "error_page 401 = @collab_login;"):
            self.expect(marker, "/collaboration", "/nc", "/api/v2/tables", "/socket.io/",
                        "/w1234567", "/account", "/_nuxt/app.js", "/dl/a")
        self.expect("internal;", "/_shop_admin")
        self.expect("/api/nocodb/access", "/_shop_admin")
        self.expect("proxy_pass_request_headers off;", "/_shop_admin")
        self.expect("proxy_set_header Cookie $http_cookie;", "/_shop_admin")
        self.assertIn("return 302 /shop/pn;", self.conf)
        self.assertIn("set $collab shop-collab:8080;", self.conf)
        self.assertIn("resolver 127.0.0.11", self.conf)
        self.assertNotIn("proxy_pass http://shop-collab:", self.conf)
        self.assertIn("proxy_set_header Upgrade", self.conf)

    def test_unavailable_collaboration_does_not_mask_permissions_or_upstream_errors(self):
        fallback = "error_page 502 504 = $collab_fallback;"
        for path in ("/collaboration", "/nc", "/w1234567", "/signin", "/api/v1/health",
                     "/api/v2/tables", "/api/v3", "/socket.io/", "/_nuxt/app.js"):
            with self.subTest(path=path):
                block = route(self.conf, path)
                self.assertIn("auth_request /_shop_admin;", block)
                self.assertIn("error_page 401 = @collab_login;", block)
                self.assertNotIn("error_page 403", block)
                self.assertIn("proxy_intercept_errors off;", block)
                self.assertIn(fallback, block)
        for path in ("/_shop_admin", "/health", "/api/accounts", "/shop/api/pn", "/shop/"):
            self.assertNotIn(fallback, route(self.conf, path))

    def test_unavailable_collaboration_returns_html_or_json(self):
        mapping = re.search(r"map \$uri \$collab_fallback \{\n(.*?)\n\}", self.conf, re.S)
        self.assertIsNotNone(mapping)
        self.assertIn("default @collab_unavailable;", mapping[1])
        pattern = re.search(r"~\*(\S+) @collab_api_unavailable;", mapping[1])[1]
        for path in ("/api/v1/health", "/api/v2/tables", "/API/V3", "/api/v3/jobs"):
            self.assertIsNotNone(re.search(pattern, path, re.I))
        for path in ("/collaboration", "/nc", "/signin", "/api/v20", "/_nuxt/app.js"):
            self.assertIsNone(re.search(pattern, path, re.I))
        page = route(self.conf, "@collab_unavailable")
        api = route(self.conf, "@collab_api_unavailable")
        self.assertIn("default_type text/html;", page)
        self.assertIn("charset utf-8;", page)
        self.assertIn('href="/shop/pn"', page)
        self.assertIn("返回商城", page)
        self.assertIn("default_type application/json;", api)
        payload = json.loads(re.search(r"return 503 '([^']+)';", api)[1])
        self.assertIn("协作表暂时无法访问", payload["detail"])
        for block in (page, api):
            self.assertIn("return 503 ", block)
            self.assertNotRegex(block, r"\$|shop-collab|nocodb|proxy_pass|https?://")

    def test_untrusted_forwarding_headers_are_replaced(self):
        for directive in ("X-Forwarded-For $remote_addr", "X-Real-IP $remote_addr",
                          "X-Forwarded-Proto $scheme", 'Forwarded ""', 'X-Remote-User ""',
                          'X-Forwarded-User ""', 'X-User-Id ""'):
            self.assertIn(f"proxy_set_header {directive};", self.conf)
        self.assertNotIn("$proxy_add_x_forwarded_for", self.conf)
        self.assertNotIn("$http_x_forwarded_proto", self.conf)
        self.assertIn("$http_x_actor_user", self.conf)
        self.assertIn("$http_x_actor_system", self.conf)


if __name__ == "__main__":
    unittest.main()
