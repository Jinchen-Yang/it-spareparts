"""Host operations for the legacy switch. Requires Linux and Python 3.10+."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass

PROJECT = "itsp-unified-prod"
CADDY = "it-spareparts-caddy-1"
STANDBY = (CADDY, "it-spareparts-db-1", "it-shop-next-db")
LEGACY_INVENTORY = (
    '{{.ID}}|{{.Names}}|{{.State}}|{{.Label "com.docker.compose.project"}}|'
    '{{.Label "com.docker.compose.service"}}'
)
INSPECT = (
    "{{.Id}}|{{.Name}}|{{.State.Status}}|"
    # Docker can omit Health entirely on unstarted containers and on workers.
    '{{with index .State "Health"}}{{.Status}}{{end}}|'
    '{{with index .Config "Labels"}}{{with index . "com.docker.compose.service"}}{{.}}{{end}}{{end}}|'
    '{{with index .State "StartedAt"}}{{.}}{{end}}|'
    '{{with index .Config "Labels"}}{{with index . "com.docker.compose.oneoff"}}{{.}}{{end}}{{end}}'
)


class SwitchError(RuntimeError):
    """Only include public diagnostics. Never log raw Caddy or crontab errors."""


def read_snapshot(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise SwitchError(f"missing or unsafe snapshot: {path.name}")
    content = path.read_bytes().decode("utf-8")
    if not content.strip():
        raise SwitchError(f"empty snapshot: {path.name}")
    return content


def sync_directory(path: Path) -> None:
    if os.name == "posix":
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def write_journal(path: Path, text: str) -> None:
    """Persist the recovery state in a private file before making any changes."""
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    staging = Path(handle.name)
    try:
        with handle:
            handle.write(text.encode())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
        sync_directory(path.parent)
    finally:
        staging.unlink(missing_ok=True)


@dataclass(frozen=True)
class Container:
    id: str
    name: str
    status: str
    health: str
    service: str
    started_at: str = ""
    oneoff: bool = False

    @property
    def transient(self) -> bool:
        return self.oneoff or self.service in {"migrate-itsp", "migrate-shop", "db-check"}

    @property
    def ready(self) -> bool:
        return self.status == "running" and self.health in ("", "healthy")

    @property
    def stopped(self) -> bool:
        return self.status in ("exited", "created")


def run(*args: str, data: str | None = None, timeout: int = 30, lock_fd: int | None = None) -> str:
    try:
        result = subprocess.run(
            args, input=data.encode() if data is not None else b"",
            pass_fds=(lock_fd,) if lock_fd is not None else (),
            capture_output=True, check=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SwitchError(f"{args[0]} {args[1]} failed ({type(exc).__name__})") from None
    return result.stdout.decode("utf-8")


class Host:
    def __init__(self, base: Path, caddyfile: Path | None = None):
        self.base = base
        self.state = base / "state"
        self.caddyfile = caddyfile if caddyfile is not None else base.parent / "it-spareparts" / "Caddyfile"
        # Mutating children must retain the deployment lock even if this CLI is killed.
        self.lock_fd: int | None = None

    def inspect(self, reference: str) -> Container:
        output = run("docker", "inspect", "--type", "container", "-f", INSPECT, reference)
        fields = output.strip().split("|")
        if len(fields) != 7 or fields[-1].casefold() not in {"", "true", "false"}:
            raise SwitchError(f"unexpected docker inspect result for {reference}")
        container_id, name, status, health, service, started_at, oneoff = fields
        return Container(
            container_id, name.removeprefix("/"), status, health, service,
            started_at, oneoff.casefold() == "true",
        )

    def legacy_inventory(self) -> str:
        return run("docker", "ps", "--all", "--no-trunc", "--format", LEGACY_INVENTORY)

    def project(self) -> list[Container]:
        ids = run(
            "docker", "ps", "--all", "--no-trunc", "--quiet",
            "--filter", f"label=com.docker.compose.project={PROJECT}",
        )
        return [self.inspect(item) for item in ids.splitlines()]

    def stop(self, container_id: str) -> None:
        if not self.inspect(container_id).stopped:
            run("docker", "stop", "--time", "120", container_id, timeout=150, lock_fd=self.lock_fd)
        if not self.inspect(container_id).stopped:
            raise SwitchError(f"stop unconfirmed: {container_id[:12]}")

    def start(self, container_id: str) -> None:
        item = self.inspect(container_id)
        if item.transient:
            raise SwitchError(f"refusing to replay one-off task: {item.name}")
        if item.stopped:
            run("docker", "start", container_id, timeout=90, lock_fd=self.lock_fd)

    def wait_ready(self, ids: list[str]) -> None:
        deadline = time.monotonic() + 90
        while True:
            waiting = [c.name for c in map(self.inspect, ids) if not c.ready]
            if not waiting:
                return
            if time.monotonic() >= deadline:
                raise SwitchError(f"containers not ready: {', '.join(waiting)}")
            time.sleep(2)

    def cron(self) -> str:
        return run("crontab", "-l")

    def install_cron(self, content: str) -> None:
        run("crontab", "-", data=content, lock_fd=self.lock_fd)
        if self.cron() != content:
            raise SwitchError("crontab readback mismatch")

    def validate(self, content: str) -> None:
        run("docker", "exec", "-i", CADDY, "caddy", "validate",
            "--config", "-", "--adapter", "caddyfile", data=content)

    def validate_tools(self) -> None:
        run("curl", "--version")

    def check_mount(self, expected: str) -> None:
        mounted = run("docker", "exec", CADDY, "cat", "/etc/caddy/Caddyfile")
        if mounted != expected or read_snapshot(self.caddyfile) != expected:
            raise SwitchError("Caddy bind mount differs from host file")

    def route(self, content: str) -> None:
        # Docker binds this single file by inode. Renaming over it would leave the
        # mounted file stale. The journal is already durable, and Caddy keeps the
        # active config until both copies have been checked and reload commits.
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(self.caddyfile, flags), "wb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SwitchError("unsafe Caddyfile")
            handle.write(content.encode())
            handle.truncate()
            handle.flush()
            os.fsync(handle.fileno())
        self.check_mount(content)
        run("docker", "exec", CADDY, "caddy", "reload",
            "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", lock_fd=self.lock_fd)

    def probe(self, public_host: str, shop_host: str, *, legacy: bool) -> None:
        shop = (shop_host, "/api/ready") if legacy else (public_host, "/shop/api/ready")
        for domain, path in ((public_host, "/health/db"), shop):
            code = run(
                "curl", "--disable", "--silent", "--noproxy", "*", "--max-time", "8",
                "--output", "/dev/null", "--write-out", "%{http_code}",
                "--resolve", f"{domain}:443:127.0.0.1", f"https://{domain}{path}",
            )
            if code != "200":
                raise SwitchError(f"HTTPS readiness failed for {domain}{path}")
