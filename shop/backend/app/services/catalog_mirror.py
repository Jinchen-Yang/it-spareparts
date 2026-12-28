"""目录各读取入口共用的镜像锁与同源版本顺序；网络读取不持锁。"""

from datetime import UTC, datetime

from sqlalchemy import text

NAMESPACE = "itsp"
# 沿用目录导入的锁键（ASCII "CATIMPRT"），也覆盖尚无 link 的首次绑定。
MIRROR_LOCK_KEY = 0x434154494D505254


def lock_mirror(session):
    """先顾问锁，再读取/锁定 link 和 PN，持有到当前事务结束。"""
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIRROR_LOCK_KEY})


def parse_source_version(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def older_than_mirror(part_id, incoming_at, *, link=None, snapshots=()):
    """只比较相同 itsp part_id；已知源版本不被更旧/无版本结果覆盖。"""
    versions = []
    if link is not None and link.source_namespace == NAMESPACE and link.part_id == part_id:
        versions.append(link.upstream_updated_at)
    for snapshot in snapshots:
        if snapshot and snapshot.get("part_id") == part_id:
            versions.extend(
                parse_source_version(snapshot.get(key))
                for key in ("upstream_updated_at", "pn_master_version")
            )
    known = [version for version in versions if version is not None]
    return bool(known) and (incoming_at is None or any(version > incoming_at for version in known))


def source_baseline(snapshot):
    """无源版本的失败/未找到结果只能应用于读取前未变化的身份与版本。"""
    snapshot = snapshot or {}
    return tuple(
        snapshot.get(key)
        for key in ("status", "part_id", "upstream_updated_at", "pn_master_version")
    )
