"""Installed operational commands. Never print Compose interpolation, raw output or env files."""

import os
from pathlib import Path
import re
import subprocess
import sys

import daily_backup
import log_summary

# The installed shell wrappers run this script by path from any working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release.heads import PSQL, STATUS, check_versions  # noqa: E402
from release.revision import ReleaseError  # noqa: E402

STANDBY = ("it-spareparts-db-1", "it-shop-next-db", "it-spareparts-caddy-1",
           "it-shop-nocodb-nocodb-1", "it-shop-nocodb-nocodb-db-1")


def compose_command(base: Path) -> list[str]:
    return [
        "docker", "compose", "--project-name", "itsp-unified-prod",
        "--env-file", str(base / "env/.env"), "--env-file", str(base / "state/release.env"),
        "-f", str(base / "compose.prod.yml"),
    ]


def standby_status() -> None:
    command = ["docker", "ps", "--all", "--format", "{{.Names}}|{{.State}}"]
    for name in STANDBY:
        command.extend(["--filter", f"name=^/{name}$"])
    result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
    states = {}
    for row in result.stdout.splitlines():
        name, _, state = row.partition("|")
        if name in STANDBY and state in ("running", "exited", "paused", "restarting", "created", "dead"):
            states[name] = state
    for name in STANDBY:
        print(f"standby={name} state={states.get(name, 'missing')}")


def status(base: Path, compose: list[str]) -> None:
    checks = subprocess.run(["bash", str(base / "bin/release.sh"), "check"], timeout=120)
    if checks.returncode:
        raise RuntimeError("Release check failed")
    db = subprocess.run([*compose, "exec", "-T", "db", *PSQL, STATUS],
                        capture_output=True, check=True, text=True, timeout=30)
    fields = db.stdout.removesuffix("\n").split("|")
    if len(fields) != 4 or not re.fullmatch("[0-9]+", fields[3]):
        raise ValueError("Unexpected database result")
    public, shop, cutovers, listings = fields
    check_versions(public, shop, cutovers)
    print(f"public_head={public} shop_head={shop} cutover_rows={cutovers} open_listings={listings}")
    standby_status()
    root = base / "backups"
    latest = max((f for f in root.iterdir() if daily_backup.daily_name(f.name)), default=None)
    if latest:
        daily_backup.verify(latest)
        print(f"latest_db_backup={latest.name} checksum=ok")
    else:
        print("latest_db_backup=none")


def main(base: Path, args: list[str]) -> int:
    command = compose_command(base)
    try:
        if args == ["backup"]:
            daily_backup.run(base, command)
        elif args == ["status"]:
            status(base, command)
        elif args[:1] == ["logs"] and len(args) <= 2:
            log_summary.show(base, command, args[1] if len(args) == 2 else "")
        else:
            raise ValueError("invalid arguments")
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        detail = str(exc) if isinstance(exc, (daily_backup.BackupError, ReleaseError)) else type(exc).__name__
        print(f"Operation failed ({detail})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(Path(__file__).resolve().parents[1], sys.argv[1:]))
