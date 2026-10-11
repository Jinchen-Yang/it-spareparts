"""默认只读预检；显式 --apply 和已审核的快照哈希才向新库、OSS 写入。"""

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.config import Settings
from app.db import Database

from .source import MigrationError, read_snapshot, validate_files
from .storage import OSSMigrationStorage
from .target import apply_snapshot, require_target, review_target


def urls_from_environment() -> tuple[str, str]:
    urls = (os.environ.get("LEGACY_DATABASE_URL", ""), os.environ.get("DATABASE_URL", ""))
    try:
        old, new = map(make_url, urls)
        if any(url.drivername != "postgresql+psycopg" or not url.database for url in (old, new)):
            raise ValueError
        # 本工具没有同库跨schema迁移模式。不同用户名不意味着不同数据库。
        if (old.host, old.port or 5432, old.database) == (new.host, new.port or 5432, new.database):
            raise MigrationError("旧库和新库不能是同一个数据库")
    except MigrationError:
        raise
    except (ValueError, TypeError, ArgumentError):
        raise MigrationError(
            "LEGACY_DATABASE_URL / DATABASE_URL 需要两个独立 PostgreSQL 连接串"
        ) from None
    return urls


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="只迁移旧 PN、PN 图片与坏件数量期初")
    parser.add_argument("--source-id", required=True, help="这份旧库快照的固定标识，重跑不得改名")
    parser.add_argument("--actor-id", type=UUID, required=True, help="新系统管理员 UUID")
    parser.add_argument("--files-root", type=Path, required=True, help="只读旧文件卷或备份的根目录")
    parser.add_argument(
        "--legacy-provider", required=True, help="旧文件记录的 storage_provider 实际值"
    )
    parser.add_argument("--report", type=Path, required=True, help="核对报告，仅写统计、不写密钥")
    parser.add_argument("--apply", action="store_true", help="显式向新库和 OSS 写入")
    parser.add_argument("--expected-source-fingerprint", help="已审核 dry-run 报告里的快照 SHA256")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.source_id):
        parser.error("source-id 仅允许 1 至 64 位字母、数字、下划线或连字符")
    if args.apply and not re.fullmatch(r"[0-9a-f]{64}", args.expected_source_fingerprint or ""):
        parser.error("--apply 必须同时提供已审核的 --expected-source-fingerprint")
    report = {
        "mode": "apply" if args.apply else "dry-run",
        "source_id": args.source_id,
        "time": datetime.now(UTC).isoformat(),
        "status": "failed",
    }
    source_engine = target = None
    try:
        old_url, new_url = urls_from_environment()
        source_engine = create_engine(old_url, connect_args={"connect_timeout": 5})
        target = Database(Settings(database_url=new_url))
        require_target(target, args.actor_id)
        snapshot = read_snapshot(source_engine)
        report.update(validate_files(snapshot, args.files_root, args.legacy_provider))
        report.update(review_target(target, snapshot, args.source_id))
        if args.apply:
            if snapshot.fingerprint != args.expected_source_fingerprint:
                raise MigrationError("旧快照与已审核预检不一致，重新预检后再执行")
            report.update(
                apply_snapshot(
                    target,
                    snapshot,
                    source_id=args.source_id,
                    actor_id=args.actor_id,
                    files_root=args.files_root,
                    provider=args.legacy_provider,
                    storage=OSSMigrationStorage(Settings(database_url=new_url)),
                )
            )
        report["status"] = "success"
    except MigrationError as error:
        report["error"] = str(error)
    except Exception:
        # 驱动/网络错误可能包含连接串、SQL参数或签名，不能原样写入报告或终端。
        report["error"] = "连接或迁移失败；检查专用账号、库版本和配置后重试，不要改动旧库"
    finally:
        if target is not None:
            target.dispose()
        if source_engine is not None:
            source_engine.dispose()
    # 报告显式覆写已指定文件，目录由操作者准备；owner-only 创建权限。
    descriptor = os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"{report['mode']}：{report['status']}；核对报告已写入指定路径。")
    return 0 if report["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
