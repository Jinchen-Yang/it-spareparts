"""一次性统一栈的跨系统业务联测。前提、数据副作用见 ../business-smoke.md。"""

import argparse
import inspect
import json
import os
import re
import secrets
import subprocess
import sys
import time
from http.client import HTTPConnection
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from portal_smoke import Browser, COOKIE, Failure, ME, PN, SHOP, check, membership, person


def docker(*args, payload=""):
    result = subprocess.run(["docker", *args], input=payload, text=True, encoding="utf-8",
                            capture_output=True, timeout=90, errors="replace")
    # Never forward stderr or raw inspect/HTTP results. Both can contain credentials.
    if result.returncode:
        kind = re.search(r"^([a-zA-Z.]+(?:Error|Exception)):", result.stderr, re.M)
        raise Failure(f"docker {args[0]} 调用失败 " + (kind.group(1) if kind else ""))
    return result.stdout.strip()


def sql(ids, query):
    return docker("exec", "-i", ids["db"], "psql", "-XqAtw", "-U", "installer", "-d",
                  "itsp_unified", "-v", "ON_ERROR_STOP=1", payload="BEGIN READ ONLY;\n" + query + ";\nROLLBACK;")


def guard(origin):
    check(os.getenv("TEST_UNIFIED_ISOLATED") == "1", "需要 TEST_UNIFIED_ISOLATED=1")
    check(origin.scheme == "http" and origin.hostname == "127.0.0.1"
          and origin.port and origin.netloc == f"127.0.0.1:{origin.port}"
          and origin.path in ("", "/") and not origin.query and not origin.fragment, "仅允许回环 HTTP 端口")
    project = os.getenv("COMPOSE_PROJECT_NAME", "")
    check(re.fullmatch(r"itsp-unified-[a-z0-9]{4,32}-drill", project)
          and not re.search("prod|live", project), "需要专用 -drill 演练项目名")
    check(not os.getenv("DOCKER_HOST") or os.getenv("DOCKER_HOST").startswith("unix://"),
          "拒绝远程 Docker")
    check(docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").startswith("unix://"),
          "需要本地 Docker socket")
    ids = {}
    for service in ("web", "db", "itsp-api", "shop-api", "shared-api"):
        cid = docker("ps", "-q", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}",
                     "--filter", f"label=com.docker.compose.service={service}")
        check(re.fullmatch("[0-9a-f]{64}", cid), f"{service} 没有唯一运行实例")
        ids[service] = cid
        [row] = json.loads(docker("inspect", cid))
        ports = {k: v for k, v in row["NetworkSettings"]["Ports"].items() if v}
        expected = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(origin.port)}]}
        check(ports == (expected if service == "web" else {}), f"{service} 端口不符合隔离约束")
        env = dict(i.split("=", 1) for i in row["Config"]["Env"] if "=" in i)
        if service in ("shop-api", "itsp-api"):
            shop = service == "shop-api"
            db = urlsplit(env["DATABASE_URL"])
            check(db.hostname == "db" and db.port == 5432 and db.path == "/itsp_unified"
                  and db.username == ("shop_app" if shop else "itsp_app")
                  and not db.query and env["UNIFIED_MODE"] == "true"
                  and env["SHARED_NOTIFY"] == env["SHARED_CYCLE"] == "true", f"{service} 配置异常")
            if shop:
                check(env["APP_ENV"] == "development" and env["PN_MASTER_WRITE_THROUGH"] == "true"
                      and env["ITSP_BASE_URL"] == "https://shared-api:8443"
                      and env.get("INVENTREE_ENABLED", "false").lower() in ("", "false", "0")
                      and env.get("TEST_CYCLE_CALLBACK_TOKEN"), "商城必须使用本地开发配置及演练令牌")
            else:
                check(env["ENVIRONMENT"] == "dev" and env.get("CYCLE_SELL_CALLBACK_TOKEN_SHA256")
                      and env["SHOP_CYCLE_SELL_URL"] == "https://shared-api:8443/api/integrations/cycle/sell-intents"
                      and env["SHOP_CATALOG_SYNC_URL"] == "https://shared-api:8443/api/integrations/catalog/parts/sync",
                      "主站必须使用本地开发配置及演练令牌")
    check(sql(ids, """SELECT NOT EXISTS(SELECT FROM public.dim_part)
                     AND NOT EXISTS(SELECT FROM shop.pn)
                     AND NOT EXISTS(SELECT FROM shop.cycle_sell_delivery)
                     AND NOT EXISTS(SELECT FROM shop.cycle_sell_setting WHERE operator_user_id IS NOT NULL)""") == "t",
          "需要空白演练库，拒绝覆盖已有目录、投递与操作员")
    return ids


def inside(cid, fn, **params):
    source = ("import os, json, sys\n" + inspect.getsource(fn)
              + "\nprint(json.dumps(" + fn.__name__ + "(**json.load(sys.stdin))))")
    output = docker("exec", "-i", cid, "python", "-B", "-c", source, payload=json.dumps(params))
    return json.loads(output.splitlines()[-1])


def internal(path, token, method, headers, data):
    import httpx
    headers["Authorization"] = "Bearer " + os.environ[token]
    with httpx.Client(timeout=30, trust_env=False, verify="/etc/itsp-dev-ca.pem") as client:
        response = client.request(method, "https://shared-api:8443/api/integrations/" + path,
                                  headers=headers, json=data)
        return [response.status_code, response.json()]


def api(cid, path, token, data=None, headers=None, expected=200):
    status, result = inside(cid, internal, path=path, token=token, headers=headers or {},
                            method="GET" if data is None else "POST", data=data)
    check(status == expected, f"{path} HTTP {status}，预期 {expected}")
    return result


def sync_mirror():
    from app.config import get_settings
    from app.db import Database
    from app.services.pn_master_sync import run_sync
    settings = get_settings()
    return run_sync(Database(settings).sessions, settings)["status"]


def seed_return(part, pn):
    from datetime import datetime, timezone
    from decimal import Decimal
    from uuid import uuid4
    from app.db import SessionLocal
    from app.models.maintenance_project import MaintenanceProject
    from app.models.maintenance_doc_import import MaintenanceRkdReturnLine
    with SessionLocal.begin() as db:
        project = MaintenanceProject(project_id=str(uuid4()), project_code=pn,
                                     display_name="联测维修", lifecycle_status="ongoing")
        db.add(project)
        db.flush()
        line = str(uuid4())
        db.add(MaintenanceRkdReturnLine(
            rkd_line_id=line, project_id=project.project_id, source="manual",
            source_ref=f"synthetic:{line}", head_no=pn, part_id=part, pn=pn,
            qty=Decimal(3), test_result="坏品", line_status="active",
            occurred_at=datetime.now(timezone.utc)))
    return line


def wait(browser, path, status):
    deadline = time.monotonic() + 75
    while True:
        item = browser.request(path)
        if item["status"] == status:
            return item
        check(time.monotonic() < deadline, f"等待 {path} 变为 {status} 超时")
        time.sleep(1)


def actor(admin, user):
    admin.login(os.environ["TEST_ADMIN_USERNAME"], os.environ["TEST_ADMIN_PASSWORD"])
    check(admin.request(ME)["manage"], "需要主站管理员")
    name = f"19{secrets.randbelow(10**9):09d}"
    password = secrets.token_urlsafe(24)
    admin.request("/api/accounts", "POST", {
        "username": name, "password": password, "role": "readonly", "is_active": True,
        "display_name": "联测" + name,
        "overrides": {"page_cycle_manage": True, "page_cycle_repair": True},
    }, 201)
    linked = membership(admin, person(admin, name), role="admin")
    user.login(name, password)
    shop = user.request(SHOP)
    uid = str(UUID(shop["user"]["id"]))
    check(uid == linked["shop_user"]["id"], "统一身份不一致")
    csrf = shop["csrf_token"]
    setting = user.request("/shop/api/cycle-sell/settings", "PUT", {"operator_user_id": uid}, csrf=csrf)
    check(setting["operator_user_id"] == uid, "操作员未绑定")
    return name, uid, csrf


def catalog(ids, admin, user, name, csrf):
    pn = "DRILL-" + secrets.token_hex(7).upper()
    request_id = str(uuid4())
    headers = {"X-Actor-System": "shop", "X-Actor-User": name, "X-Request-Id": request_id}
    master = (ids["shop-api"], "pn-master/parts", "ITSP_PN_MASTER_TOKEN")
    first = api(*master, {"pn_std": pn}, headers)
    check(first["created"] and first["pn_std"] == pn and first["version"], "PN 创建失败")
    check(api(*master, {"pn_std": pn}, headers) == first, "PN 幂等重试结果不同")
    conflict = api(*master, {"pn_std": pn + "X"}, headers, 422)
    check(conflict["detail"]["code"] == "request_id_reused", "PN 异载荷重放未拒绝")
    part = int(first["part_id"])
    check(sql(ids, f"SELECT count(*) FROM public.integration_request_log WHERE request_id='{request_id}'") == "1",
          "PN 重试产生重复请求记录")
    print("PASS PN 创建及幂等，等待目录自动回写", flush=True)
    row = wait(admin, f"/api/parts/master/{part}/catalog-sync", "succeeded")
    check(row["enabled"] and row["receiptStatus"] in ("applied", "unchanged")
          and row["partId"] == part and row["attempts"] >= 1, "主站目录回执无效")
    delivery = str(UUID(row["deliveryId"]))
    pn_id = str(UUID(sql(ids, f"""
        SELECT l.pn_id FROM shop.catalog_part_link l JOIN shop.catalog_delivery_receipt r
          ON r.part_id=l.part_id
        WHERE r.delivery_id='{delivery}' AND r.status='{row['receiptStatus']}'
          AND l.source_namespace='itsp' AND l.status='active' AND l.part_id={part}""")))
    print("PASS 目录回执及 PN 绑定，执行商城增量同步", flush=True)
    check(inside(ids["shop-api"], sync_mirror) in ("completed", "current"), "增量同步失败")
    path = f"{PN}/{pn_id}"
    revision = user.request(path)["catalog_revision"]
    summary = "联测-" + pn
    result = user.request(path, "PATCH", {"summary": summary, "expected_catalog_revision": revision}, csrf=csrf)
    check(result["catalog_revision"] > revision and result["summary"] == summary, "商城更新未生效")
    user.request(path, "PATCH", {"summary": "过期写入", "expected_catalog_revision": revision}, 409, csrf=csrf)
    saved = api(ids["shop-api"], f"pn-master/parts/{part}", "ITSP_PN_MASTER_TOKEN", headers=headers)
    check(saved["version"] != first["version"] and saved["fields"]["summary"] == summary
          and user.request(path)["summary"] == summary, "两边内容或版本不一致")
    check(sql(ids, f"""SELECT count(*) FROM public.integration_request_log
                       WHERE method='PATCH' AND path LIKE '%/parts/{part}'""") == "1",
          "写穿请求次数不符")
    print("PASS 商品编辑写穿及旧版本拒绝", flush=True)
    return part, pn, pn_id


REPAIRS = "/api/cycle/repair-records"


def repair(user, part, line):
    key = str(uuid4())
    headers = {"Authorization": "Bearer " + user.token, "Cookie": f"{COOKIE}={user.cookie}",
               "Idempotency-Key": key, "Content-Type": "application/json",
               "Origin": user.origin.geturl().rstrip("/")}
    body = {"part_id": part, "fixed_qty": 2, "scrap_qty": 1}
    previous = None
    for retry in (False, True):
        conn = HTTPConnection(user.origin.hostname, user.origin.port, timeout=20)
        try:
            conn.request("POST", REPAIRS, json.dumps(body).encode(), headers)
            response = conn.getresponse()
            raw = response.read()
            check(response.status == 201, f"维修提交 HTTP {response.status}")
            check((response.getheader("Idempotent-Replayed") == "true") == retry, "维修幂等标记错误")
            result = json.loads(raw)
            check(not retry or previous == result, "维修重试创建了不同结果")
            previous = result
        finally:
            conn.close()
    path = REPAIRS + "/" + str(UUID(previous["record_id"]))
    detail = user.request(path)
    check(all(detail[k] == v for k, v in body.items())
          and [(s["receipt_id"], s["qty"]) for s in detail["sources"]] == [(line, 3)],
          "维修结果或来源数量不符")
    print("PASS 维修 3 件，修好 2 件，报废 1 件，重试复用同一单据", flush=True)
    intent = wait(user, path + "/sell-intent", "delivered")
    check(intent["receipt_status"] == "applied" and intent["qty"] == 2 and intent["attempts"] >= 1,
          "主站维修回执不符")
    return {"schemaVersion": 2, "deliveryId": str(UUID(intent["delivery_id"])), "partId": part,
            "unitId": intent["unit_id"], "conditionBucket": "good", "qty": 2}


def verify_stock(ids, user, operator, pn_id, wire):
    delivery = wire["deliveryId"]
    rows = user.request("/shop/api/cycle-sell/deliveries")
    check(rows["total"] == len(rows["items"]) == 1, "商城投递条数错误")
    row = rows["items"][0]
    check(row["delivery_id"] == delivery and row["part_id"] == wire["partId"]
          and row["status"] == "applied" and row["condition_bucket"] == "good"
          and row["qty"] == row["qty_on_hand"] == 2 and row["buyable"], "商城可买库存不符")
    check(sql(ids, f"""
        SELECT (SELECT count(*)=1 AND bool_and(t.kind='in' AND t.qty=2 AND t.balance_after=2
                  AND t.external_reference='{delivery}' AND t.operator_id='{operator}'
                  AND t.origin->>'source'='维修' AND s.grade='good')
                FROM shop.stock_txn t JOIN shop.sku s ON t.sku_id=s.id WHERE s.pn_id='{pn_id}')
          AND (SELECT sum(qty_on_hand)=2 AND sum(qty_on_hand) FILTER (WHERE grade='good')=2
               FROM shop.sku WHERE pn_id='{pn_id}')""") == "t", "维修入库流水或余额错误")


def replay(ids, wire):
    for qty, status in ((2, "unchanged"), (3, "conflict")):
        receipt = api(ids["itsp-api"], "cycle/sell-intents", "SHOP_CYCLE_SELL_TOKEN", {**wire, "qty": qty})
        check(receipt["status"] == status and receipt.get("blockCode") is None
              and all(receipt[k] == wire[k] for k in ("schemaVersion", "deliveryId", "partId", "unitId")),
              f"维修重复投递未返回 {status}")
    body = {"schemaVersion": 1, "deliveryId": wire["deliveryId"],
            "shopOrderLineId": "SYN-" + uuid4().hex, "qty": 1}
    for action in ("mark-sold", "revert-sold"):
        result = api(ids["shop-api"], f"cycle/{action}", "TEST_CYCLE_CALLBACK_TOKEN", body, expected=409)
        check(result["detail"] == "phase_deferred", f"{action} v1 回流响应不符")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    origin = urlsplit(parser.parse_args().url)
    ids = guard(origin)
    admin, user = Browser(origin), Browser(origin)
    name, operator, csrf = actor(admin, user)
    print("PASS 隔离检查、统一登录及商城经办人", flush=True)
    part, pn, pn_id = catalog(ids, admin, user, name, csrf)
    line = inside(ids["itsp-api"], seed_return, part=part, pn=pn)
    wire = repair(user, part, line)
    verify_stock(ids, user, operator, pn_id, wire)
    replay(ids, wire)
    verify_stock(ids, user, operator, pn_id, wire)
    user.logout()
    admin.logout()
    print("PASS 商城入库 2 件且仅一次，异载荷冲突，v1 售出与撤销回流按约定拒绝")


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        sys.exit(f"FAIL {exc}")
    except Exception as exc:
        tb = exc.__traceback__
        while tb.tb_next and tb.tb_next.tb_frame.f_code.co_filename == __file__:
            tb = tb.tb_next
        sys.exit(f"FAIL {type(exc).__name__} at {tb.tb_frame.f_code.co_name}:{tb.tb_lineno}")
