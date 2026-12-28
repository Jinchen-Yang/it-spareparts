"""在一次性测试库上验收统一入口。会留下两个随机测试账号（含一名商城管理员）和测试 PN。

TEST_UNIFIED_ISOLATED=1、TEST_ADMIN_USERNAME、TEST_ADMIN_PASSWORD 须由环境传入。
python ops/unified/tests/portal_smoke.py --url http://127.0.0.1:8080 [--api-only]
默认参考价必须返回 200。试验库未配上游时可加 --allow-price-unavailable。
"""

import argparse
import json
import os
import secrets
import sys
from copy import copy
from http.client import HTTPConnection, HTTPSConnection
from http.cookies import SimpleCookie
from urllib.parse import urlsplit
from uuid import UUID

COOKIE = "itsp_shop_sid"
ME = "/api/unified/me"
PEOPLE = "/api/unified/people"
SHOP = "/shop/api/auth/me"
PERMS = "/api/auth/session-permissions"
PN = "/shop/api/pn"
LOGOUT = "/api/unified/logout"


class Failure(Exception):
    pass


def check(condition, message):
    if not condition:
        raise Failure(message)


class Browser:
    """直连固定本机端口，不使用代理，不跟随跳转。凭据只保留在内存中。"""

    def __init__(self, origin):
        self.origin = origin
        self.cookie = self.token = ""

    def request(self, path, method="GET", data=None, expected=200, *, csrf="", html=False):
        headers = {"Origin": self.origin.geturl().rstrip("/")}
        if self.cookie:
            headers["Cookie"] = f"{COOKIE}={self.cookie}"
        if self.token and path.startswith("/api/") and path != "/api/auth/login":
            headers["Authorization"] = "Bearer " + self.token
        if csrf:
            headers["X-CSRF-Token"] = csrf
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        connection = HTTPSConnection if self.origin.scheme == "https" else HTTPConnection
        conn = connection(self.origin.hostname, self.origin.port, timeout=15)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            raw = response.read()
        finally:
            conn.close()
        statuses = expected if isinstance(expected, tuple) else (expected,)
        label = "/api/accounts/{username}" if path.startswith("/api/accounts/") else path
        check(response.status in statuses, f"{method} {label} HTTP {response.status}, 预期 {statuses}")
        if path == LOGOUT:
            check("Set-Cookie" not in response.headers, "退出响应可能覆盖其他标签页的新会话")
        for header in response.headers.get_all("Set-Cookie", []):
            cookies = SimpleCookie(header)
            if COOKIE in cookies:
                item = cookies[COOKIE]
                check(item["path"] == "/" and item["httponly"], "商城 Cookie 缺少根路径或 HttpOnly")
                check(item["samesite"].lower() == "lax", "商城 Cookie 的 SameSite 错误")
                check(bool(item["secure"]) == (self.origin.scheme == "https"), "Secure 属性错误")
                self.cookie = item.value
        if html:
            check(response.headers.get_content_type() == "text/html" and b"<script" in raw,
                  "静态入口未返回应用 HTML")
            return raw
        if response.status == 204:
            return None
        if response.status >= 400 and len(statuses) == 1:
            return None
        return json.loads(raw)

    def login(self, username, password):
        previous = self.cookie
        result = self.request("/api/auth/login", "POST", {"username": username, "password": password})
        self.token = result["token"]
        check(self.token and self.cookie and self.cookie != previous, "登录未签发新会话")

    def revoked(self):
        self.request(ME, expected=401)
        self.request(SHOP, expected=401)

    def logout(self):
        self.request(LOGOUT, "POST", expected=204)
        self.revoked()  # 保留原 Bearer 与 Cookie，验证服务端已撤销两者。
        self.token = ""


def person(admin, name):
    return next(p for p in admin.request(PEOPLE)["people"] if p["username"] == name)


def create(admin, name, password, active):
    admin.request("/api/accounts", "POST", {
        "username": name, "password": password, "role": "readonly",
        "display_name": "验收" + name, "is_active": active,
    }, 201)
    row = person(admin, name)
    if active:
        check(row["itsp"] and row["shop"] and row["shop_user"]["role"] == "user", "在用账号建号未默认开通商城员工")
    else:
        check(row["itsp"] and not row["shop"] and row["shop_user"] is None, "停用账号建号不应自动绑定")
    return row


def membership(admin, row, *, itsp=True, shop=True, role="user", purchase=False):
    previous = row["shop_user"]
    result = admin.request(f"{PEOPLE}/{row['id']}", "PUT", {
        "version": row["version"], "itsp": itsp, "shop": shop, "shop_role": role,
        "shop_user_id": previous["id"] if previous else None, "can_view_purchase": purchase,
    })
    user = result["shop_user"]
    UUID(user["id"])
    check(not previous or previous["id"] == user["id"], "原商城 UUID 发生变化")
    check(result["itsp"] is itsp and result["shop"] is shop and user["role"] == role
          and user["can_view_purchase"] is purchase, "模块授权写入不符")
    return result


def verify(browser, row):
    me = browser.request(ME)
    shop = row["shop_user"]
    check(me["id"] == row["id"] and me["itsp"] is row["itsp"] and me["shop"] is row["shop"]
          and me["shop_admin"] is (shop["role"] == "admin") and not me["manage"], "主站身份错误")
    browser.request(PERMS, expected=200 if row["itsp"] else 403)
    browser.request(PEOPLE, expected=403)
    result = browser.request(SHOP)
    for key in ("id", "username", "display_name", "role", "can_view_purchase"):
        check(result["user"][key] == shop[key], f"商城身份字段 {key} 不符")
    browser.request("/shop/api/users", expected=200 if me["shop_admin"] else 403)
    check(result["csrf_token"], "缺少 CSRF")
    return result["csrf_token"]


def price(browser, pn_id, restricted, allow_unavailable):
    expected = (200, 503) if allow_unavailable else 200
    result = browser.request(f"{PN}/{pn_id}/price-ref", expected=expected)
    if allow_unavailable and "detail" in result:
        check("参考价只读数据源未配置或暂不可用" in result["detail"], "非预期参考价错误")
        print("SKIP 参考价上游返回 503，未验证价格明细过滤")
        return
    check(result["purchase_restricted"] is restricted, "采购价可见性错误")
    if restricted:
        check(all(item["kind"] == "sale" for item in result["prices"]), "泄露采购价")
    print("PASS 参考价过滤标志", restricted)


def employee_lifecycle(admin, browser, row, password, pn_id, allow_unavailable):
    row = membership(admin, row, itsp=False, purchase=True)
    name, original_id = row["username"], row["shop_user"]["id"]
    path = "/api/accounts/" + name
    browser.login(name, password)
    verify(browser, row)
    price(browser, pn_id, False, allow_unavailable)
    admin.request(path + "/active", "PUT", {"is_active": False})
    browser.revoked()
    browser.request("/api/auth/login", "POST", {"username": name, "password": password}, 401)
    disabled = person(admin, name)
    check(not disabled["is_active"] and not disabled["shop_user"]["active"]
          and not disabled["shop_user"]["can_view_purchase"], "停用未同步撤销商城采购价权限")
    display = "改名验收" + name
    admin.request(path, "PUT", {"display_name": display})
    admin.request(path + "/active", "PUT", {"is_active": True})
    browser.revoked()
    restored = person(admin, name)
    user = restored["shop_user"]
    check(restored["is_active"] and not restored["itsp"] and restored["shop"]
          and user["active"] and user["id"] == original_id and user["role"] == "user",
          "仅商城员工恢复后模块、角色或绑定错误")
    check(restored["display_name"] == user["display_name"] == display, "商城显示名未同步")
    check(not user["can_view_purchase"], "恢复账号时不应自动恢复采购价授权")
    browser.login(name, password)
    verify(browser, restored)
    price(browser, pn_id, True, allow_unavailable)
    print("PASS 仅商城员工停用、改名、恢复、原会话失效、采购价权限保持撤销")
    return restored


def run(origin, api_only, allow_unavailable):
    admin = Browser(origin)
    if not api_only:
        check(admin.request("/", html=True) != admin.request("/shop/", html=True),
              "商城与主站返回相同的应用入口")
        print("PASS 主站和商城静态入口")
    admin.login(os.environ["TEST_ADMIN_USERNAME"], os.environ["TEST_ADMIN_PASSWORD"])
    check(admin.request(ME)["manage"], "需要实名主站管理员")
    prefix = "19" + f"{secrets.randbelow(10**8):08d}"
    first, second = prefix + "1", prefix + "2"
    password, other = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    a = create(admin, first, password, True)
    b = create(admin, second, other, False)
    browser = Browser(origin)
    browser.login(first, password)
    check(browser.request(ME)["shop"], "在用人员未默认获得商城入口")
    csrf = verify(browser, a)
    print("PASS 在用账号默认开通商城员工")
    b = membership(admin, b, itsp=False, role="admin")
    admin.request(f"/api/accounts/{second}/active", "PUT", {"is_active": True})
    print("PASS 停用账号显式配置仅商城管理员后启用")
    item = {"pn_display": "SMOKE-" + prefix}
    source = browser.request(
        "/api/integrations/resale/parts/price-reference?pn=" + item["pn_display"],
        expected=(401, 404),
    )
    check(source["detail"] == "PN 只读凭据无效"
          or (allow_unavailable and source["detail"] == "PN 只读导出尚未启用"),
          "主站参考价导出入口或服务凭据校验异常")
    print("PASS 个人登录不能直接调用主站参考价导出", source["detail"])
    browser.request(PN, "POST", item, 403)
    pn_id = browser.request(PN, "POST", item, 201, csrf=csrf)["id"]
    price(browser, pn_id, True, allow_unavailable)
    a = membership(admin, a, purchase=True)
    browser.revoked()
    browser.login(first, password)
    csrf = verify(browser, a)
    price(browser, pn_id, False, allow_unavailable)
    prior = copy(browser)
    browser.login(second, other)
    verify(browser, b)
    mixed = copy(browser)
    mixed.token = prior.token
    mixed.request(ME, expected=401)
    browser.request(PN, "POST", item, 403, csrf=csrf)
    mixed.request(LOGOUT, "POST", expected=204)
    prior.revoked()
    verify(browser, b)
    browser.logout()
    print("PASS 手机号切换、仅商城管理员、旧 CSRF 拒绝、跨标签退出不影响新会话")
    a = employee_lifecycle(admin, browser, a, password, pn_id, allow_unavailable)
    membership(admin, a, shop=False)
    browser.revoked()
    browser.login(first, password)
    check(not browser.request(ME)["shop"], "撤权后仍有商城入口")
    browser.request(SHOP, expected=401)
    browser.logout()
    admin.logout()
    print("PASS 撤销商城授权、旧会话失效、统一退出")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="本机隔离测试网关源地址")
    parser.add_argument("--api-only", action="store_true", help="不检查静态页面")
    parser.add_argument("--allow-price-unavailable", action="store_true",
                        help="仅试验环境允许参考价上游未配置或暂不可用时跳过明细验证")
    args = parser.parse_args()
    url = urlsplit(args.url)
    check(url.scheme in {"http", "https"} and url.hostname in {"127.0.0.1", "::1", "localhost"}
          and url.username is None and url.password is None and not url.query and not url.fragment
          and url.path in ("", "/") and url.port != 0, "只允许本机测试网关源地址")
    check(os.environ.get("TEST_UNIFIED_ISOLATED") == "1", "仅限隔离测试库，须设置 TEST_UNIFIED_ISOLATED=1")
    check(os.environ.get("TEST_ADMIN_USERNAME") and os.environ.get("TEST_ADMIN_PASSWORD"),
          "缺少 TEST_ADMIN_USERNAME 或 TEST_ADMIN_PASSWORD")
    run(url, args.api_only, args.allow_price_unavailable)


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        sys.exit(f"FAIL {exc}")
    except Exception as exc:
        sys.exit(f"FAIL {type(exc).__name__}，请检查测试网关、环境或响应格式")
