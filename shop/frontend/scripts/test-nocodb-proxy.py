"""运行真实 nginx 的原生 NocoDB 路由/管理员门禁回归；仅创建并清理本机隔离容器。

python3 scripts/test-nocodb-proxy.py --frontend-image <已构建前端镜像>
默认 nginx 与 Node 镜像必须已在本地存在；脚本不拉取镜像、不连接业务数据库。
"""
from __future__ import annotations

import argparse
import gzip
import http.client
import json
import pathlib
import subprocess
import tempfile
import time
import unittest
import uuid

PARSER = argparse.ArgumentParser()
PARSER.add_argument("--frontend-image", default="nginx:1.27-alpine")
PARSER.add_argument("--config", type=pathlib.Path, help="待验证 nginx.conf；默认前端构建配置")
PARSER.add_argument("--node-image", default="nocodb/nocodb:2026.09.1")
PARSER.add_argument("--assets-proxy", action="store_true", help="验证独立静态副本模式")
ARGS = PARSER.parse_args()
ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG = ARGS.config.resolve() if ARGS.config else ROOT / "nginx.conf"

STUB = r"""
const http = require('node:http');
const mode = process.env.STUB_MODE;
const calls = [];
http.createServer(async (req, res) => {
  let body = ''; for await (const chunk of req) body += chunk;
  if (req.url === '/__stats') {
    res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(calls)); return;
  }
  calls.push({path:req.url,method:req.method,bodyBytes:body.length,
    original:req.headers['x-original-uri'],upgrade:req.headers.upgrade});
  if (mode === 'assets') {
    if (req.url.startsWith('/api/')) { res.statusCode = 418; res.end('wrong API upstream'); return; }
    res.setHeader('Content-Type', req.url.startsWith('/assets/') ? 'application/javascript' : 'text/html');
    res.setHeader('Cache-Control', 'private');
    res.end(req.url.startsWith('/assets/') ? "const description = 'product';\n".repeat(256) : '<!doctype html><html lang="zh-CN">Shop</html>'); return;
  }
  if (mode === 'backend' && req.url === '/api/nocodb/access') {
    const cookie = req.headers.cookie || '';
    res.statusCode = cookie === 'role=admin' ? 204 : cookie === 'role=staff' ? 403 : cookie === 'role=unavailable' ? 503 : 401;
    res.end(); return;
  }
  res.setHeader('Content-Type', 'application/json');
  const value = {owner:mode,path:req.url,method:req.method,upgrade:req.headers.upgrade};
  if (req.url === '/api/pn?compression=1') value.description = 'Chinese product text '.repeat(256);
  res.end(JSON.stringify(value));
}).listen(mode === 'backend' ? 8000 : mode === 'assets' ? 80 : 8080, '0.0.0.0');
"""


def docker(*args: str) -> str:
    result = subprocess.run(["docker", *args], text=True, capture_output=True, check=True)
    return result.stdout.strip()


class NativeProxyTests(unittest.TestCase):
    network: str
    containers: list[str] = []
    port: int
    nocodb: str
    backend: str
    temporary: tempfile.TemporaryDirectory
    paths = (
        "/nc", "/?continueAfterOnboardingFlow=/nc", "/?continueAfterOnboardingFlow=%2Fnc", "/nc/base-id/view-id?sort=PN", "/w123abcd/members", "/signIn/",
        "/signup/invite", "/reset/token", "/account/tokens", "/admin", "/projects",
        "/_nuxt/example.js", "/api/v1/auth/user/signin", "/api/v2/meta/bases",
        "/api/v3/meta/bases/base/swagger", "/auth/token/refresh", "/user/password/change",
        "/dl/a/b/photo.webp", "/dltemp/token/photo.jpg", "/download/export.csv",
        "/data/view/row", "/jobs/listen", "/socket.io/?EIO=4&transport=polling",
        "/js/swagger-ui-bundle.js", "/css/swagger-ui.css", "/plugins/s3.png", "/icon.png",
    )

    @classmethod
    def setUpClass(cls):
        suffix = uuid.uuid4().hex[:10]
        cls.network = f"shop-native-proxy-{suffix}"
        cls.temporary = tempfile.TemporaryDirectory(prefix="shop-native-proxy-")
        script = pathlib.Path(cls.temporary.name) / "stub.js"
        script.write_text(STUB)
        html = pathlib.Path(cls.temporary.name) / "html"
        (html / "assets").mkdir(parents=True)
        (html / "index.html").write_text('<!doctype html><html lang="zh-CN">Shop</html>')
        (html / "assets" / "cache-fixture-a1b2c3.js").write_text("const description = 'product';\n" * 256)
        try:
            for image in {ARGS.frontend_image, ARGS.node_image}:
                docker("image", "inspect", image)
            docker("network", "create", cls.network)
            for mode in (("backend", "nocodb", "assets") if ARGS.assets_proxy else ("backend", "nocodb")):
                name = f"{cls.network}-{mode}"
                docker("run", "-d", "--name", name, "--network", cls.network,
                       "--network-alias", "shop-assets-123abcd" if mode == "assets" else mode,
                       "--memory", "128m", "--cpus", ".25",
                       "--entrypoint", "node", "-e", f"STUB_MODE={mode}",
                       "-v", f"{script}:/stub.js:ro", ARGS.node_image, "/stub.js")
                cls.containers.append(name)
                setattr(cls, mode, name)
            proxy = f"{cls.network}-proxy"
            docker("run", "-d", "--name", proxy, "--network", cls.network,
                   "--memory", "128m", "--cpus", ".25", "-p", "127.0.0.1::80",
                   "-v", f"{CONFIG}:/etc/nginx/conf.d/default.conf:ro",
                   "-v", f"{html}:/usr/share/nginx/html:ro", ARGS.frontend_image)
            cls.containers.append(proxy)
            cls.port = int(docker("port", proxy, "80/tcp").rsplit(":", 1)[1])
            for _ in range(60):
                try:
                    status, _, _ = cls.request("/api/pn")
                    if status == 200:
                        return
                except OSError:
                    pass
                time.sleep(.1)
            raise RuntimeError("isolated nginx did not become ready")
        except Exception:
            for name in cls.containers:
                log = subprocess.run(["docker", "logs", "--tail", "15", name], capture_output=True, text=True)
                print(name, log.stdout, log.stderr)
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        for name in reversed(cls.containers):
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        cls.containers.clear()
        if getattr(cls, "network", None):
            subprocess.run(["docker", "network", "rm", cls.network], capture_output=True)
        if getattr(cls, "temporary", None):
            cls.temporary.cleanup()

    @classmethod
    def request(cls, path, role=None, method="GET", body=None, extra=None):
        headers = {"Cookie": f"role={role}"} if role else {}
        headers.update(extra or {})
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=4)
        try:
            conn.request(method, path, body=body, headers=headers)
            res = conn.getresponse()
            headers = dict(res.getheaders())
            content = res.read()
            if headers.get("Content-Encoding") == "gzip":
                content = gzip.decompress(content)
            return res.status, headers, content.decode()
        finally:
            conn.close()

    @classmethod
    def stats(cls, name, port):
        code = f"fetch('http://127.0.0.1:{port}/__stats').then(r=>r.text()).then(console.log)"
        return json.loads(docker("exec", name, "node", "-e", code))

    def test_01_anonymous_cannot_reach_any_native_surface(self):
        before = len(self.stats(self.nocodb, 8080))
        for path in self.paths:
            with self.subTest(path=path):
                status, headers, _ = self.request(path)
                self.assertEqual(status, 302)
                self.assertEqual(headers["Location"], "/pn")
        self.assertEqual(len(self.stats(self.nocodb, 8080)), before)

    def test_02_staff_gets_chinese_denial_without_upstream_access(self):
        before = len(self.stats(self.nocodb, 8080))
        for path in self.paths:
            with self.subTest(path=path):
                status, _, body = self.request(path, "staff")
                self.assertEqual(status, 403)
                self.assertIn("仅管理员可以访问协作表", body)
        self.assertEqual(len(self.stats(self.nocodb, 8080)), before)

    def test_03_admin_paths_and_queries_are_forwarded_unchanged(self):
        for path in self.paths:
            with self.subTest(path=path):
                status, _, body = self.request(path, "admin")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {"owner": "nocodb", "path": path, "method": "GET"})

    def test_04_mutation_uses_bodyless_get_for_admin_check(self):
        path = "/api/v2/tables/t/records?ignored=no"
        status, _, body = self.request(path, "admin", "POST", '{"PN":"A"}')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["method"], "POST")
        last = self.stats(self.backend, 8000)[-1]
        self.assertEqual((last["path"], last["method"], last["bodyBytes"], last["original"]),
                         ("/api/nocodb/access", "GET", 0, path))

    def test_05_socket_upgrade_headers_are_preserved(self):
        status, _, body = self.request("/socket.io/?EIO=4", "admin", extra={"Upgrade": "websocket", "Connection": "Upgrade"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["upgrade"], "websocket")

    def test_06_shop_apis_and_internal_gate_remain_separate(self):
        for path in ("/api/pn?q=内存", "/api/auth/me", "/api/v10/future", "/api/v2-not-native"):
            # URL-escape the one non-ASCII search term; nginx must retain its bytes.
            path = path.replace("内存", "%E5%86%85%E5%AD%98")
            status, _, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["owner"], "backend")
        self.assertEqual(self.request("/api/nocodb/access", "admin")[0], 204)
        self.assertEqual(self.request("/api/nocodb/access")[0], 401)
        self.assertEqual(self.request("/_nocodb_access", "admin")[0], 404)
        for path in ("/", "/?continueAfterOnboardingFlow=/pn", "/?unrelated=1", "/pn", "/ncc/not-native", "/w123abcd-too-long"):
            status, _, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertNotIn('"owner":"nocodb"', body)
        status, headers, _ = self.request("/collaboration")
        self.assertEqual((status, headers["Location"]), (302, "/nc"))

    def test_07_failed_authorization_service_fails_closed(self):
        before = len(self.stats(self.nocodb, 8080))
        self.assertEqual(self.request("/nc", "unavailable")[0], 500)
        self.assertEqual(len(self.stats(self.nocodb, 8080)), before)

    def test_08_cache_headers_keep_html_fresh_and_business_data_out_of_http_cache(self):
        status, headers, _ = self.request("/assets/cache-fixture-a1b2c3.js")
        self.assertEqual(status, 200)
        self.assertIn("immutable", headers["Cache-Control"])
        self.assertIn("Expires", headers)
        for path in ("/", "/pn", "/m/capture"):
            self.assertEqual(self.request(path)[1]["Cache-Control"], "no-cache")
        for path in ("/api/pn", "/api/auth/me", "/api/uploads/resumable"):
            self.assertEqual(self.request(path)[1]["Cache-Control"], "no-store")
        # 鉴权错误同样不留在浏览器 HTTP 缓存。
        self.assertEqual(self.request("/api/nocodb/access")[1]["Cache-Control"], "no-store")

    def test_09_compression_preserves_static_and_api_content(self):
        for path in ("/assets/cache-fixture-a1b2c3.js", "/api/pn?compression=1"):
            plain = self.request(path)
            compressed = self.request(path, extra={"Accept-Encoding": "gzip"})
            self.assertEqual((compressed[0], compressed[2]), (plain[0], plain[2]))
            self.assertEqual(compressed[1]["Content-Encoding"], "gzip")
            self.assertIn("Accept-Encoding", compressed[1]["Vary"])

    @unittest.skipUnless(ARGS.assets_proxy, "仅独立静态副本模式")
    def test_10_only_static_routes_use_new_copy(self):
        before = len(self.stats(self.assets, 80))
        for path in ("/pn", "/m/pn?page=1", "/m/capture", "/assets/cache-fixture-a1b2c3.js"):
            self.assertEqual(self.request(path)[0], 200)
        self.assertEqual(len(self.stats(self.assets, 80)) - before, 4)
        self.assertEqual(self.request("/api/pn")[0], 200)
        self.assertEqual(self.request("/nc", "admin")[0], 200)
        self.assertEqual(len(self.stats(self.assets, 80)) - before, 4)

    def test_99_stopped_nocodb_does_not_stop_shop(self):
        docker("stop", "-t", "1", self.nocodb)
        status, _, body = self.request("/api/pn", "admin")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["owner"], "backend")
        self.assertEqual(self.request("/pn")[0], 200)
        # DNS 缓存已失效返回 502；仍缓存已停容器的地址时连接超时返回 504。
        self.assertIn(self.request("/nc", "admin")[0], (502, 504))


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
