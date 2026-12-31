"""Check the intended revision on each long-lived service, including workers."""

import ipaddress
import json
import os
from pathlib import Path
import subprocess

from rollback.domains import read_domains
from rollback.host import Container, Host, PROJECT, run

from .heads import PSQL, VERSIONS, check_versions
from .live_tasks import TaskLaunch
from .revision import REPOSITORIES, ReleaseError, Revision

SHOP = REPOSITORIES["SHOP"]
IMAGES = {
    "itsp-api": REPOSITORIES["ITSP"],
    "shop-api": SHOP,
    "shop-worker": SHOP,
    "shop-agent": SHOP,
    "stock-listings": SHOP,
    "nocodb-bridge": SHOP,
    "web": REPOSITORIES["WEB"],
}
WORKER_MODULES = {
    "shop-worker": "app.worker",
    "shop-agent": "app.agents.worker",
    "stock-listings": "app.xgj.open_worker",
    "nocodb-bridge": "app.nocodb_worker",
}
WORKERS = tuple(WORKER_MODULES)
TASK_SERVICES = ("itsp-api", "shop-api", *WORKERS)
SERVICES = {"db", "shared-api", "shop-collab", *IMAGES}


def check_task_gates(services: dict, base: Path, revision: str) -> dict[str, TaskLaunch]:
    """Require the release-specific, read-only gate on all task-capable processes."""
    common = {
        "/run/itsp-tasks": base / "state/tasks",
        "/app/worker_gate.py": base / "release/worker_gate.py",
    }
    launches = {}
    for name in TASK_SERVICES:
        service = services[name]
        env = service.get("environment", {})
        key, mode = ("ENVIRONMENT", "prod") if name == "itsp-api" else ("APP_ENV", "production")
        if (env.get("ITSP_TASK_RELEASE") != revision or env.get("UNIFIED_MODE") != "true"
                or env.get(key) != mode):
            raise ReleaseError(f"Task release environment mismatch: {name}")
        required = common.copy()
        entrypoint = []
        if name != "nocodb-bridge":
            entrypoint = ["python", "-B", "/etc/itsp-shared.py", "entry"]
            required["/etc/itsp-shared.py"] = base / "repo/ops/unified/shared.py"
        elif any(m.get("target") == "/etc/itsp-shared.py" for m in service.get("volumes", [])):
            raise ReleaseError(f"Unexpected shared entrypoint mount: {name}")
        for target, source in required.items():
            mounts = [m for m in service.get("volumes", []) if m.get("target") == target]
            if (len(mounts) != 1 or mounts[0].get("type") != "bind"
                    or mounts[0].get("read_only") is not True
                    or mounts[0].get("source") != str(source)):
                raise ReleaseError(f"Task gate mount mismatch: {name}")
        # Compose may serialize an omitted entrypoint as null. Reject explicit
        # commands and non-list values, including false and the empty string.
        configured = service.get("entrypoint")
        if ([] if configured is None else configured) != entrypoint:
            raise ReleaseError(f"Task gate entrypoint mismatch: {name}")
        command = service.get("command")
        if name in WORKER_MODULES:
            if command != ["python", "-B", "/app/worker_gate.py", "python", "-m", WORKER_MODULES[name]]:
                raise ReleaseError(f"Task gate command mismatch: {name}")
        elif (not isinstance(command, list) or command[:2] != ["uvicorn", "app.main:app"]
              or not all(isinstance(arg, str) for arg in command)):
            raise ReleaseError(f"API command mismatch: {name}")
        launches[name] = TaskLaunch(
            tuple(entrypoint), tuple(command), revision, key, mode,
            {target: str(source) for target, source in required.items()},
        )
    return launches


def check_running(containers: list[Container], expected: set[str]) -> dict[str, Container]:
    """Reject orphans and duplicates. Exited one-shot jobs do not serve traffic."""
    active = {}
    for container in containers:
        if container.stopped:
            continue
        name = container.service
        if container.oneoff or name not in expected or name in active:
            raise ReleaseError("Unexpected service or replica in production project")
        if not container.ready or (name not in WORKERS and container.health != "healthy"):
            raise ReleaseError(f"Service not healthy: {name}")
        active[name] = container
    missing = expected.difference(active)
    if missing:
        raise ReleaseError(f"Missing services: {', '.join(sorted(missing))}")
    return active


def verify_database(running: dict[str, Container]) -> None:
    # Pin the query to the same container whose storage was checked.
    result = run("docker", "exec", running["db"].id, *PSQL, VERSIONS)
    fields = result.removesuffix("\n").split("|")
    if len(fields) != 3:
        raise ReleaseError("Unexpected database version response")
    check_versions(*fields)


class Stack:
    def __init__(self, base: Path, revision: Revision):
        self.base = base
        self.revision = revision
        self.host = Host(base)
        self.pgdata = None
        self.task_launches: dict[str, TaskLaunch] = {}
        self.lock_fd: int | None = None
        self.compose_args = [
            "docker", "compose", "--project-name", PROJECT,
            "--env-file", "env/.env", "-f", "compose.prod.yml",
        ]

    def compose(self, *args: str, timeout: int = 180) -> str:
        # The previous successful release.env must not override a new candidate.
        result = subprocess.run(
            [*self.compose_args, *args], cwd=self.base,
            env={**os.environ, "RELEASE_SHA": self.revision.sha},
            # Keep the deployment lock until the last in-flight Compose command exits.
            pass_fds=(self.lock_fd,) if self.lock_fd is not None else (),
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=timeout,
        )
        return result.stdout.decode("utf-8")

    def definitions(self) -> None:
        self.task_launches = {}
        config = json.loads(self.compose("config", "--format", "json"))
        services = config["services"]
        if set(services) != SERVICES:
            raise ReleaseError("Compose service set differs from release contract")
        mounts = [v for v in services["db"]["volumes"]
                  if v["type"] == "bind" and v["target"] == "/var/lib/postgresql/data"]
        if len(mounts) != 1 or mounts[0].get("read_only"):
            raise ReleaseError("Expected an existing writable PostgreSQL bind mount")
        self.pgdata = mounts[0]["source"]
        for service, repository in IMAGES.items():
            if services[service]["image"] != f"{repository}:{self.revision.sha}":
                raise ReleaseError(f"Version drift in Compose: {service}")
        launches = check_task_gates(services, self.base, self.revision.sha)
        public, shop = read_domains(self.base)
        environment = services["shop-api"]["environment"]
        if (environment["SHOP_PUBLIC_ORIGIN"] != f"https://{public}"
                or not environment["XGJ_OPEN_API_IMAGE_BASE"].startswith(f"https://{shop}/")):
            raise ReleaseError("Public host mismatch")
        web = services["web"]
        ipaddress.IPv4Address(web["environment"]["CADDY_PROXY_IP"])
        network = ipaddress.IPv4Network(config["networks"]["private"]["ipam"]["config"][0]["subnet"])
        gateway = ipaddress.IPv4Address(web["networks"]["private"]["ipv4_address"])
        if gateway not in network or gateway in (network.network_address, network.broadcast_address):
            raise ReleaseError("Invalid private gateway address")
        self.compose("--profile", "migrate", "config", "--quiet")
        self.task_launches = launches

    def check_storage(self, db: Container) -> None:
        actual = run(
            "docker", "inspect", "--type", "container", "--format",
            '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}'
            '{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}', db.id,
        ).strip()
        if not self.pgdata or actual != f"bind|{self.pgdata}|true":
            raise ReleaseError("Database storage differs from configured bind mount")

    def images(self) -> dict[str, str]:
        expected = {}
        for repository in sorted(set(IMAGES.values())):
            image = f"{repository}:{self.revision.sha}"
            info = run(
                "docker", "image", "inspect", "--format",
                '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}', image,
            ).strip()
            image_id, _, revision = info.partition("|")
            if not image_id or revision != self.revision.sha:
                raise ReleaseError(f"Image revision mismatch: {repository}")
            expected[repository] = image_id
        return expected

    def verify_live_tasks(self, running: dict[str, Container]) -> None:
        if set(self.task_launches) != set(TASK_SERVICES):
            raise ReleaseError("Missing approved task service definitions")
        for name in TASK_SERVICES:
            self.task_launches[name].verify(running[name])

    def verify(self, images: dict[str, str]) -> None:
        running = check_running(self.host.project(), SERVICES)
        self.check_storage(running["db"])
        for name, repository in IMAGES.items():
            actual = run(
                "docker", "inspect", "--type", "container", "--format",
                "{{.Config.Image}}|{{.Image}}", running[name].id,
            ).strip()
            if actual != f"{repository}:{self.revision.sha}|{images[repository]}":
                raise ReleaseError(f"Running image mismatch: {name}")
        self.verify_live_tasks(running)
        self.probe()
        verify_database(running)
        if check_running(self.host.project(), SERVICES) != running:
            raise ReleaseError("Service set changed during verification")

    def probe(self) -> None:
        self.host.probe(*read_domains(self.base), legacy=False)

    def start(self, *services: str) -> None:
        self.compose(
            "up", "--no-deps", "--no-build", "--pull", "never", "--force-recreate",
            "--wait", "--wait-timeout", "180", *services, timeout=360,
        )
