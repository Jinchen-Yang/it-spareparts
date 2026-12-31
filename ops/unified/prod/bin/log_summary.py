"""Read operational logs through an allowlist. Drop arbitrary paths, payloads and errors."""

import json
import math
from pathlib import Path
import re
import subprocess

SERVICES = (
    "db", "shared-api", "itsp-api", "shop-api", "shop-worker", "shop-agent",
    "stock-listings", "nocodb-bridge", "web", "shop-collab",
)
STAGES = {
    "check", "stop_unified", "start_previous", "switch", "recover", "recovered",
    "partial", "complete", "failed", "start", "published", "failed_lock",
    "failed_publish", "failed_prune", "build", "migrate", "deploy", "verify",
}
ROUTES = {"itsp_api", "shop_api", "integration", "static", "page", "health", "collaboration"}
METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"}
STAGE = re.compile(r"^\[([0-9T:Z-]{20})\] \[(BACKUP|ROLLBACK|DEPLOY)\] stage=([a-z_]+)$")
LEVEL = re.compile(r"\b(ERROR|WARNING|WARN|CRITICAL|FATAL|INFO|DEBUG)\b")


def http_summary(event: dict) -> str | None:
    method, status = event.get("method"), event.get("status")
    if not isinstance(method, str) or method not in METHODS or type(status) is not int:
        return None
    if not 100 <= status <= 599:
        return None
    if event.get("event") == "http_access" and event.get("service") in ("itsp", "shop"):
        source = event["service"]
        duration = event.get("duration_ms")
        request_id = event.get("request_id")
        scale = 1
    elif isinstance(event.get("route"), str) and event["route"] in ROUTES:
        source = event["route"]
        duration = event.get("duration")
        request_id = event.get("id")
        scale = 1000
    else:
        return None
    result = f"{source} {method} status={status}"
    if type(duration) in (int, float) and 0 <= duration <= 1e10 and math.isfinite(duration):
        result += f" duration_ms={duration * scale:.3f}"
    if isinstance(request_id, str) and re.fullmatch("[0-9a-f]{32}", request_id):
        result += f" request_id={request_id}"
    return result


def summarize(line: str) -> str:
    entry = STAGE.fullmatch(line.strip())
    if entry and entry[3] in STAGES:
        return entry[0]
    prefix, bar, message = line.partition("|")
    service = re.sub(r"-[0-9]+$", "", prefix.strip()) if bar else ""
    if service not in SERVICES:
        service, message = "log", line
    if "audit_write_failed" in message:
        return f"{service} ERROR audit_write_failed"
    _, brace, data = message.partition("{")
    if brace:
        try:
            event = json.loads(brace + data)
        except (ValueError, RecursionError):
            event = None
        if isinstance(event, dict) and (summary := http_summary(event)):
            return summary
    level = LEVEL.search(message)
    return f"{service} {level[1] if level else 'event'} [redacted]"


def show(base: Path, compose: list[str], source: str) -> None:
    if source in ("--deploy", "--backup", "--rollback"):
        filename = source[2:] + ".log"
        path = base / "logs" / filename
        if source == "--deploy" and not path.exists():
            # Old releases named the deployment log by date.
            path = max(path.parent.glob("deploy-????????.log"), default=path)
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError
        command = ["tail", "-n", "120"]
        if source == "--deploy":
            command.append("-f")
        command.append(str(path))
    elif source in SERVICES:
        command = [*compose, "logs", "--no-color", "--tail=120", source]
    elif not source:
        command = [*compose, "logs", "--no-color", "--tail=80", "--follow"]
    else:
        raise ValueError("unknown log source")

    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", errors="replace") as logs:
        try:
            for line in logs.stdout:
                print(summarize(line), flush=True)
            if logs.wait() != 0:
                raise RuntimeError("log reader failed")
        finally:
            if logs.poll() is None:
                logs.terminate()
