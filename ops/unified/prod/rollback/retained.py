"""Read-only attestation for separately operated sites on the deployment host.

An operator reviews exact container identities and installs the private inventory
before deployment. Discovery never writes state or adds entries to that inventory.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import TYPE_CHECKING

from . import host as docker
from .host import Host, PROJECT, SwitchError

if TYPE_CHECKING:
    from .legacy import Instance


ID = re.compile("[a-f0-9]{64}")
MAX_BYTES = 256 * 1024
MAX_SITES = 128
STATIC_CONFIG = {"/etc/nginx/nginx.conf", "/etc/nginx/conf.d/default.conf"}
ISOLATED = re.compile(
    r"it-shop-(?:drill\d+-\d{8}T\d{4}Z|rbdrill)-(?:api|db)"
    r"|it-shop-nocodb-sandbox-nocodb(?:-bridge|-db)?-\d+"
)

# Use Docker's selected fields so that secrets in the environment are never read.
_FIELDS = {
    "id": ".Id", "name": ".Name", "state": ".State.Status", "image": ".Image",
    "started": ".State.StartedAt", "privileged": ".HostConfig.Privileged",
    "entry": ".Config.Entrypoint", "cmd": ".Config.Cmd", "mounts": ".Mounts",
    "networks": ".NetworkSettings.Networks", "ports": ".NetworkSettings.Ports",
}
_LABELS = {"project": "project", "service": "service", "oneoff": "oneoff"}
INSPECT = "{" + ",".join([
    *(f'"{key}":{{{{json {expr}}}}}' for key, expr in _FIELDS.items()),
    '"health":{{with index .State "Health"}}{{json .Status}}{{else}}""{{end}}',
    *(f'"{key}":{{{{with index .Config "Labels"}}}}{{{{with index . "com.docker.compose.{label}"}}}}'
      '{{json .}}{{else}}""{{end}}{{else}}""{{end}}' for key, label in _LABELS.items()),
]) + "}"


def _require(ok: object) -> None:
    if not ok:
        raise SwitchError("Invalid or changed retained site")


def _unique(items: list[tuple]) -> dict:
    data = dict(items)
    _require(len(data) == len(items))
    return data


def _private(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)


def _manifest(state: Path) -> list[dict]:
    path = state / "retained-sites.json"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    _require(_private(info) and not state.is_symlink())
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        actual = os.fstat(handle.fileno())
        _require(_private(actual) and os.path.samestat(actual, info))
        content = handle.read(MAX_BYTES + 1)
    _require(len(content) <= MAX_BYTES)
    data = json.loads(content, object_pairs_hook=_unique)
    _require(isinstance(data, dict) and set(data) == {"version", "sites"})
    _require(type(data["version"]) is int and data["version"] == 1)
    sites = data["sites"]
    _require(isinstance(sites, list) and 0 < len(sites) <= MAX_SITES)
    _require(all(isinstance(site, dict) for site in sites))
    return sites


def _inspect(ids: set[str]) -> dict[str, dict]:
    _require(ids and all(ID.fullmatch(key) for key in ids))
    result = docker.run("docker", "inspect", "--type", "container", "-f", INSPECT, *sorted(ids))
    items = [json.loads(line) for line in result.splitlines()]
    rows = {item["id"]: item for item in items}
    _require(rows.keys() == ids and len(items) == len(ids))
    for row in rows.values():
        # Docker may reorder mounts. The full mount configuration participates
        # in the fingerprint, independent of iteration order.
        row["mounts"] = sorted(row["mounts"] or [], key=lambda m: m["Destination"])
    return rows


def _archive_frontend(row: dict, name: str) -> None:
    # Some historical Compose releases used "run" to keep their static frontend
    # up. Their application containers in the same project remain subject to
    # the normal writer checks, including the original stopped snapshot.
    _require(re.fullmatch(r"shop-xgj-[0-9a-f]{12}", row["project"]))
    _require(row["service"] == "frontend" and name == row["project"] + "-frontend")
    _require(len(row["mounts"]) == 1 and row["mounts"][0]["Destination"] == "/etc/nginx/conf.d/default.conf")
    fmt = "{{.Id}}|{{.State.Pid}}|{{.State.StartedAt}}|{{.HostConfig.PidMode}}"
    result = docker.run("docker", "inspect", "--type", "container", "-f", fmt, row["id"])
    key, pid, started, mode = result.strip().split("|")
    _require(key == row["id"] and row["started"] == started and mode in ("", "private"))
    _require(re.fullmatch("[1-9][0-9]*", pid))
    proc = Path("/proc") / pid
    _require(os.readlink(proc / "exe") == "/usr/sbin/nginx")
    _require((proc / "comm").read_text(encoding="ascii").strip() == "nginx")


def _validate_site(row: dict, kind: str) -> dict:
    name = row["name"].removeprefix("/")
    _require(row["state"] == "running" and row["health"] in ("", "healthy") and row["started"])
    oneoff = row["oneoff"].lower()
    _require(row["privileged"] is False and oneoff in ("", "false", "true"))
    _require(row["project"] != PROJECT and re.fullmatch("sha256:[0-9a-f]{64}", row["image"]))
    _require(row["networks"] and "host" not in row["networks"])
    networks = sorted(item["NetworkID"] for item in row["networks"].values())
    _require(all(ID.fullmatch(key) for key in networks))
    if kind == "static":
        _require(name.endswith(("-frontend", "-web")) or re.fullmatch("it-shop-cache-assets-[0-9a-f]+", name))
        _require(row["service"] in ("", "frontend", "web"))
        _require(row["entry"] == ["/docker-entrypoint.sh"] and row["cmd"] == ["nginx", "-g", "daemon off;"])
        _require(all(m["RW"] is False and m["Destination"] in STATIC_CONFIG for m in row["mounts"]))
        if oneoff == "true":
            _archive_frontend(row, name)
    else:
        _require(kind == "isolated" and oneoff != "true" and ISOLATED.fullmatch(name))
        _require(all(ipaddress.ip_address(p["HostIp"]).is_loopback
                     for bindings in (row["ports"] or {}).values() for p in bindings or []))
    payload = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    return {
        "id": row["id"], "name": name, "kind": kind, "image": row["image"],
        "networks": networks, "fingerprint": hashlib.sha256(payload).hexdigest(),
    }


def review_rows(ids: list[str], kind: str) -> list[dict]:
    """Show selected candidates for review. Actual isolation is checked again at use time."""
    _require(0 < len(ids) <= MAX_SITES and len(ids) == len(set(ids)))
    rows = _inspect(set(ids))
    return [_validate_site(rows[key], kind) for key in ids]


def _check_isolation(site: dict, production: list[dict]) -> None:
    networks = site["networks"]
    ids = {item["NetworkID"] for item in networks.values()}
    for other in production:
        attached = other["networks"] or {}
        # A stopped legacy container can still have the network name but no ID.
        _require(networks.keys().isdisjoint(attached))
        _require(ids.isdisjoint(n.get("NetworkID") for n in attached.values()))
        for m in site["mounts"]:
            path = PurePosixPath(m["Source"])
            _require(path.is_absolute() and ".." not in path.parts)
            for other_mount in other["mounts"]:
                other_path = PurePosixPath(other_mount["Source"])
                _require(not (path.is_relative_to(other_path) or other_path.is_relative_to(path)))


def verify_sites(
    host: Host, extra: dict[str, Instance], inventory: dict[str, Instance],
    projects: set[str], expected: set[str],
) -> None:
    """Reviewed instances are checked on every inventory and never started or stopped."""
    try:
        state = getattr(host, "state", None)
        sites = _manifest(state) if state is not None else []
        if not sites:
            if extra:
                raise SwitchError(f"Unlisted legacy instance: {next(iter(extra.values())).name}")
            return
        _require(len(sites) == len(extra) and {site["id"] for site in sites} == extra.keys())
        protected = expected | {
            key for key, instance in inventory.items()
            if instance.project == PROJECT or instance.infrastructure
        }
        _require(protected.isdisjoint(extra))
        # A renamed Compose replica still carries the reviewed service labels.
        services = {(item.project, item.service) for item in extra.values() if item.project}
        for key, item in inventory.items():
            if (key not in protected and key not in extra and item.state not in {"created", "exited"}
                    and (item.project, item.service) in services):
                raise SwitchError("Unlisted retained service replica")
        rows = _inspect(protected | extra.keys())
        production = [rows[key] for key in protected]
        for site in sites:
            key = site["id"]
            instance, row = extra[key], rows[key]
            _require(instance.name == site["name"] and instance.state == "running")
            _require(instance.project == row["project"] and instance.service == row["service"])
            _require(_validate_site(row, site["kind"]) == site)
            if site["kind"] == "isolated":
                _require(instance.project not in projects)
                _check_isolation(row, production)
    except (OSError, KeyError, IndexError, AttributeError, TypeError, ValueError, RecursionError):
        raise SwitchError("Invalid retained site inventory") from None
