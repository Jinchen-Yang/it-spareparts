"""Rehearse a trusted daily database copy on an isolated Linux Docker host."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import backup
from prod.bin import daily_backup


def require_private_file(dump: Path) -> None:
    backup.require(not dump.stat().st_mode & 0o077 and dump.stat().st_uid == os.geteuid(),
                   "日备文件须由当前用户持有且仅限本人读写")


def rehearse(folder: Path) -> dict:
    backup.local_engine()
    backup.require_private_directory(folder)
    digest = daily_backup.verify(folder)
    dump = folder / daily_backup.DUMP
    require_private_file(dump)
    image = backup.inspect("image", "postgres:15")["Id"]
    records = backup.rehearse_database(image, dump, expected=None)
    backup.require(daily_backup.verify(folder) == digest, "演练时源备份发生变化")
    backup.require(records.get("table:unified.cycle_cutover") == 1, "缺少唯一接管登记")
    return {
        "scope": "daily_database_only",
        "archive": folder.name,
        "dump_sha256": digest,
        "database_rehearsed": True,
        "heads": backup.inventory_heads(records),
        "tables": sum(key.startswith("table:") for key in records),
        "verified_at_unix": int(time.time()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="绝对路径，指向 daily-<UTC> 目录副本")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        summary = rehearse(args.folder)
    except (backup.Refused, daily_backup.BackupError) as exc:
        sys.exit(f"日备演练失败。{exc}")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"日备演练失败。{type(exc).__name__}")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
