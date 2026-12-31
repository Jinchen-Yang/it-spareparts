"""Build a read-only inventory. Recheck the exact same plan under the execution lock."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
import re

from .domains import read_domains
from .host import Container, Host, STANDBY, SwitchError, read_snapshot
from .legacy import COLLAB, verify_instances
from .task_state import deployment_hash

LEGACY_PREFIXES = ("itsp-release-", "it-shop-", "shop-cycle-", "shop-xgj-")
# Support services first on recovery. Any additional application still participates.
START_ORDER = {"shared-api": 0, "shop-collab": 0, "itsp-api": 1, "shop-api": 1, "web": 2}


@dataclass(frozen=True)
class Plan:
    database: str
    unified: dict[str, str]
    legacy: dict[str, str]
    retained: dict[str, str]
    live_route: str
    old_route: str
    live_cron: str
    old_cron: str
    release_hash: str
    public_host: str
    shop_host: str

    def serialize(self) -> str:
        return json.dumps(asdict(self))

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.serialize().encode()).hexdigest()

    @property
    def paused_cron(self) -> str:
        # Retain common tasks. Pause schedules unique to either deployment.
        remaining = Counter(self.old_cron.splitlines(keepends=True))
        shared = []
        for line in self.live_cron.splitlines(keepends=True):
            if remaining[line]:
                remaining[line] -= 1
                shared.append(line)
        return "".join(shared)


def inventory(containers: list[Container]) -> tuple[str, dict[str, str]]:
    """Use actual project labels, including replicas and orphaned services."""
    for container in containers:
        if container.transient and not container.stopped:
            raise SwitchError(f"active one-off task: {container.name}")
    databases = [c for c in containers if c.service == "db" and not c.transient]
    if len(databases) != 1 or not databases[0].ready:
        raise SwitchError("unified database missing or unhealthy")
    database = databases[0].id
    active = {}
    for container in sorted(containers, key=lambda c: (START_ORDER.get(c.service, 3), c.name)):
        if container.id == database or container.stopped:
            continue
        if container.status != "running":
            raise SwitchError(f"unstable unified container: {container.name}")
        active[container.id] = container.name
    return database, active


def read_legacy(
    host: Host, snapshot: str, unified_ids: set[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """A rollback plan may contain only applications that can be started again."""
    restart: tuple[dict[str, str], dict[str, str]] = ({}, {})
    _check_snapshot(host, snapshot, unified_ids, restart=restart)
    return restart


def assert_legacy_stopped(host: Host, snapshot: str, unified_ids: set[str]) -> None:
    """Read-only release barrier. Never export a restart set for one-off processes."""
    _check_snapshot(host, snapshot, unified_ids, restart=None)


def _check_snapshot(
    host: Host, snapshot: str, unified_ids: set[str],
    *, restart: tuple[dict[str, str], dict[str, str]] | None,
) -> None:
    names = [line.strip() for line in snapshot.splitlines() if line.strip()]
    if len(names) != len(set(names)):
        raise SwitchError("duplicate legacy container")
    legacy, retained = restart if restart is not None else ({}, {})
    exited_only = set()
    for name in dict.fromkeys([*STANDBY, *names]):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
            raise SwitchError("invalid legacy container name")
        container = host.inspect(name)
        if (container.name != name or container.id in unified_ids
                or container.id in legacy or container.id in retained):
            raise SwitchError(f"unexpected legacy identity: {name}")
        if container.transient or container.service.startswith("migrate-"):
            if not (restart is None and container.oneoff and container.status == "exited"
                    and container.service == "backend" and re.fullmatch("shop-xgj-[0-9a-f]{12}-backend", name)):
                raise SwitchError(f"unexpected legacy identity: {name}")
            exited_only.add(container.id)
        infrastructure = name in STANDBY or name in COLLAB
        if container.ready and infrastructure:
            retained[container.id] = name
        elif container.stopped and name.startswith(LEGACY_PREFIXES) and not infrastructure:
            legacy[container.id] = name
        else:
            raise SwitchError(f"invalid legacy container state: {name}")
    if not legacy:
        raise SwitchError("no stopped legacy containers to start")
    verify_instances(host, legacy, retained, active=False, exited_only=frozenset(exited_only))


def preflight(host: Host) -> Plan:
    previous = read_snapshot(host.state / "running_containers.before")
    old_route = read_snapshot(host.state / "Caddyfile.before")
    old_cron = read_snapshot(host.state / "crontab.before")
    release = deployment_hash(host.state)
    live_route = read_snapshot(host.caddyfile)
    if old_route == live_route:
        raise SwitchError("legacy route already installed")
    host.validate_tools()
    host.check_mount(live_route)
    containers = host.project()
    database, unified = inventory(containers)
    if not unified:
        raise SwitchError("no active unified services")
    legacy, retained = read_legacy(host, previous, {c.id for c in containers})
    host.validate(live_route)
    host.validate(old_route)
    try:
        public_host, shop_host = read_domains(host.base)
    except ValueError:
        raise SwitchError("invalid PUBLIC_HOST or SHOP_HOST in env/.env") from None
    return Plan(
        database, unified, legacy, retained, live_route, old_route, host.cron(),
        old_cron, release, public_host, shop_host,
    )
