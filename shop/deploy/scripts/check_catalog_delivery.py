"""验证 ITSP → 商城 PN 即时投递的配置与路由。两个探针的请求体均为空对象。"""

import argparse
import hashlib
import hmac
import json
import re
import subprocess

PATH = "/api/integrations/catalog/parts/sync"
HOST = "shop.ybwznt.com"
ENABLED = {"1", "true", "yes", "y", "t", "on"}

# 在参与发布的容器里发请求，沿用它的网络与证书信任。标准库不会跟随重定向。
# token 只经过本地 Docker 的 stdin；stdout 只传回 HTTP 状态码。
PROBE = """
import http.client
import sys

phase, host, path = sys.argv[1:]
token = sys.stdin.read()
for authorized in (False, True):
    if phase == "live":
        conn = http.client.HTTPSConnection(host, timeout=8)
    else:
        conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=8)
    try:
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + token
        conn.request("POST", path, body=b"{}", headers=headers)
        status = conn.getresponse().status
        print(status, flush=True)
        if not authorized and status != 401:
            break
    finally:
        conn.close()
"""


class GateError(RuntimeError):
    pass


def docker(*args, stdin=None):
    try:
        result = subprocess.run(
            ["docker", "--host", "unix:///var/run/docker.sock", *args],
            input=stdin,
            capture_output=True,
            check=True,
            timeout=25,
        )
    except (OSError, subprocess.SubprocessError):
        raise GateError("无法读取运行容器或完成目录通知探针") from None
    return result.stdout


def running_env(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise GateError("请指定一个 Docker 容器名或 ID")
    # Docker 只返回本链路的配置，其他业务凭据不进入发布程序。
    template = (
        "{{println .Id .State.Running}}{{range .Config.Env}}"
        '{{$key := index (split . "=") 0}}'
        '{{if eq $key "SHOP_CATALOG_SYNC_ENABLED" "SHOP_CATALOG_SYNC_URL" '
        '"SHOP_CATALOG_SYNC_TOKEN" "CATALOG_SYNC_ENABLED" "CATALOG_SYNC_TOKEN_SHA256"}}'
        "{{println (json .)}}{{end}}{{end}}"
    )
    lines = docker("inspect", "--type", "container", "--format", template, name).splitlines()
    container_id, running = lines[0].decode().split()
    if running != "true":
        raise GateError("目录通知容器未运行")
    values = {}
    for line in filter(None, lines[1:]):
        key, _, value = json.loads(line).partition("=")
        if key in values:
            raise GateError("容器存在重复的目录通知配置")
        values[key] = value
    return container_id, values


def probe(container_id, phase, token):
    output = docker(
        "exec", "-i", container_id, "python", "-c", PROBE, phase, HOST, PATH, stdin=token.encode()
    )
    codes = output.split()
    if codes != [b"401", b"422"]:
        summary = " / ".join(c.decode() for c in codes if re.fullmatch(rb"[0-9]{3}", c))
        raise GateError(f"目录通知探针期望 401 / 422，实际为 {summary or '未知'}")


def check(phase, sender, receiver):
    sender_id, source = running_env(sender)
    receiver_id, target = running_env(receiver)
    if source.get("SHOP_CATALOG_SYNC_ENABLED", "").lower() not in ENABLED:
        raise GateError("ITSP 即时投递开关未开启")
    if target.get("CATALOG_SYNC_ENABLED", "").lower() not in ENABLED:
        raise GateError("商城即时投递接收开关未开启")
    if source.get("SHOP_CATALOG_SYNC_URL") != f"https://{HOST}{PATH}":
        raise GateError("ITSP 配置的商城即时投递地址与生产入口不符")
    token = source.get("SHOP_CATALOG_SYNC_TOKEN", "")
    if not re.fullmatch(r"[!-~]{32,256}", token):
        raise GateError("ITSP 即时投递凭据缺失或格式不符")
    digest = hashlib.sha256(token.encode()).hexdigest()
    expected = target.get("CATALOG_SYNC_TOKEN_SHA256", "").strip().lower()
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or not hmac.compare_digest(digest, expected):
        raise GateError("商城接收摘要缺失或两端凭据不匹配")
    probe(receiver_id if phase == "candidate" else sender_id, phase, token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("candidate", "live"))
    parser.add_argument("--sender", required=True, help="当前或候选 ITSP API 容器")
    parser.add_argument("--receiver", required=True, help="本次接收商城目录通知的 API 容器")
    args = parser.parse_args()
    try:
        check(args.phase, args.sender, args.receiver)
    except GateError as exc:
        parser.exit(1, f"{exc}\n")
    print(f"目录通知 {args.phase} 配置配对通过，匿名 401，认证空请求 422")
