"""PN 主数据增量同步：消费 itsp /changes，更新本地只读快照。

游标是 itsp 返回的 next_cursor；同时保存对应更新时间，下一轮从该时间回退
PN_MASTER_SYNC_OVERLAP_SECONDS（默认 10 分钟）重读，重复行再按 version 去重。
只处理 catalog_part_link 中 active 且已绑定 PN 的 part；merged 墓碑只计数。
"""

import argparse
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from app.catalog_import_models import CatalogPartLink
from app.config import Settings, get_settings
from app.db import Database
from app.models import PN, now_utc
from app.pn_master_models import PnMasterMergeConflict, PnMasterSyncState
from app.services.catalog import refresh_catalog
from app.services.catalog_mirror import lock_mirror, older_than_mirror, parse_source_version
from app.services.itsp_pn_master import (
    PnMasterNotConfigured,
    PnMasterUnavailable,
    build_pn_master_client,
    map_detail,
)
from app.services.pn_master_follow import follow_merge

logger = logging.getLogger(__name__)

NAMESPACE = "itsp"
ACTOR_USER = "pn-master-sync"
# 与目录导入、NocoDB 投影的顾问锁错开（ASCII "PNMSYNC"）。
SYNC_LOCK_KEY = 0x504E4D53594E43
CHANGES_LIMIT = 500
BATCH_LIMIT = 200
SAFE_PAGE_LIMIT = 10_000
# 边界行缺少可解析 version 时不回退重叠窗口，改用已保存的 cursor。
_PRESERVED_SNAPSHOT_KEYS = (
    "sales_record_count",
    "sales_record_count_as_of",
    "sales_record_count_part_id",
    "sales_record_count_pn_norm",
    "list_seen_at",
    "needs_review",
)


@dataclass(frozen=True)
class _State:
    cursor: str | None
    cursor_updated_at: datetime | None


def _advisory_lock(session) -> bool:
    return bool(
        session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": SYNC_LOCK_KEY})
    )


def _parse_version(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def _read_state(sessions) -> _State:
    with sessions.begin() as session:
        state = session.get(PnMasterSyncState, 1)
        if state is None:
            state = PnMasterSyncState(id=1)
            session.add(state)
        return _State(state.cursor, state.cursor_updated_at)


def _first_page_params(state: _State, settings: Settings) -> tuple[str | None, str | None]:
    """首页参数：有更新时间用 since 回退；否则用已保存的 after；首轮都为空。

    契约规定 after 是不透明游标，不能自行构造；按时间回读必须用 since。
    """
    if state.cursor_updated_at is not None and settings.pn_master_sync_overlap_seconds > 0:
        start = state.cursor_updated_at - timedelta(seconds=settings.pn_master_sync_overlap_seconds)
        return None, start.isoformat()
    return state.cursor, None


def _validate_envelope(envelope: dict, after: str | None) -> None:
    items = envelope.get("items")
    next_cursor = envelope.get("next_cursor")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise PnMasterUnavailable("主数据 changes 返回格式无效")
    if type(envelope.get("has_more")) is not bool:
        raise PnMasterUnavailable("主数据 changes 返回格式无效")
    if not items and envelope["has_more"]:
        raise PnMasterUnavailable("主数据 changes 空页仍声明有更多")
    if items and not isinstance(next_cursor, str):
        raise PnMasterUnavailable("主数据 changes 返回格式无效")
    if items and next_cursor == after:
        # 非空页游标未前进会导致同一页无限重放。
        raise PnMasterUnavailable("主数据 changes 游标未前进")
    for item in items:
        if (
            type(item.get("part_id")) is not int
            or not isinstance(item.get("status"), str)
            or not isinstance(item.get("version"), str)
        ):
            raise PnMasterUnavailable("主数据 changes 返回格式无效")


def _active_candidates(
    items: list[dict],
) -> tuple[dict[int, dict], dict[int, int], Counter]:
    """按 part_id 取每页最后一条 active 变更；merged 墓碑单独返回。"""
    counts = Counter()
    candidates: dict[int, dict] = {}
    tombstones: dict[int, int] = {}
    for item in items:
        if item["status"] == "merged":
            counts["merged"] += 1
            target = item.get("merged_into_id")
            if type(target) is int and target > 0:
                tombstones[item["part_id"]] = target
            else:
                counts["merged_unresolved"] += 1
            continue
        if item["status"] != "active":
            counts["skipped"] += 1
            continue
        candidates[item["part_id"]] = item
    return candidates, tombstones, counts


def _linked_targets(sessions, part_ids: list[int]) -> dict[int, tuple]:
    """只返回 active link 且已绑定 PN 的 part；同时读本地版本用于去重。"""
    if not part_ids:
        return {}
    with sessions() as session:
        rows = session.execute(
            select(CatalogPartLink.part_id, CatalogPartLink.pn_id, PN.itsp_snapshot)
            .join(PN, PN.id == CatalogPartLink.pn_id)
            .where(
                CatalogPartLink.source_namespace == NAMESPACE,
                CatalogPartLink.status == "active",
                CatalogPartLink.part_id.in_(part_ids),
                CatalogPartLink.pn_id.is_not(None),
            )
        ).all()
    return {
        part_id: (pn_id, (snapshot or {}).get("pn_master_version"))
        for part_id, pn_id, snapshot in rows
    }


def apply_detail(session, part_id: int, detail: dict, now) -> str:
    """锁内重新校验 link 与版本；返回 updated／unchanged／missing。"""
    if detail.get("part_id") != part_id or detail.get("status") != "active":
        return "missing"
    lock_mirror(session)
    link = session.scalar(
        select(CatalogPartLink)
        .where(
            CatalogPartLink.source_namespace == NAMESPACE,
            CatalogPartLink.part_id == part_id,
            CatalogPartLink.status == "active",
            CatalogPartLink.pn_id.is_not(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None or link.pn_id is None:
        return "missing"
    pn = session.get(PN, link.pn_id, with_for_update=True, populate_existing=True)
    if pn is None:
        return "missing"
    old = pn.itsp_snapshot or {}
    if older_than_mirror(
        part_id, parse_source_version(detail["version"]), link=link, snapshots=(old,)
    ):
        return "unchanged"
    if old.get("part_id") == part_id and old.get("pn_master_version") == detail["version"]:
        return "unchanged"
    mapped = map_detail(detail)
    snapshot = {**mapped}
    # /changes 不携带销售聚合；保留上一轮可信值，不能因增量刷新清空。
    for key in _PRESERVED_SNAPSHOT_KEYS:
        if key in old:
            snapshot[key] = old[key]
    snapshot["pn_master_version"] = detail["version"]
    # M1：同时保留 itsp summary 与 description 原值，供后续写穿/回退计算。
    raw_fields = detail.get("fields") or {}
    old_raw = old.get("pn_master_fields") or {}
    snapshot["pn_master_fields"] = {
        "summary": raw_fields.get("summary", old_raw.get("summary")),
        "description": raw_fields.get("description", old_raw.get("description")),
    }
    snapshot["checked_at"] = now.isoformat()
    snapshot["fetch_started_at"] = now.isoformat()
    snapshot.pop("error", None)
    pn.itsp_snapshot = snapshot
    link.pn_std = detail["pn_std"][:256]
    link.upstream_updated_at = _parse_version(detail["version"]) or now
    link.last_seen_at = now
    refresh_catalog(session, pn)
    return "updated"


def _record_run(sessions, *, error):
    with sessions.begin() as session:
        state = session.get(PnMasterSyncState, 1, with_for_update=True)
        if state is None:
            state = PnMasterSyncState(id=1)
            session.add(state)
        state.last_run_at = now_utc()
        state.last_error = error


def _safe_error(failure: Exception) -> str:
    message = str(failure).strip() or type(failure).__name__
    return f"{type(failure).__name__}: {message}"[:500]


def _run(sessions, settings: Settings, provider, *, max_pages: int | None, actor_user: str):
    started = time.monotonic()
    state = _read_state(sessions)
    after, since = _first_page_params(state, settings)
    counts = Counter()
    pages = 0
    max_seen = None
    error = None
    tombstones: dict[int, int] = {}
    followed: set[int] = set()
    try:
        while max_pages is None or pages < max_pages:
            if pages >= SAFE_PAGE_LIMIT:
                raise PnMasterUnavailable("主数据 changes 页数超出安全上限")
            envelope = provider.changes(
                after=after,
                limit=CHANGES_LIMIT,
                since=since,
                actor_user=actor_user,
            )
            _validate_envelope(envelope, after)
            items = envelope["items"]
            page_cursor = envelope.get("next_cursor")
            candidates, page_tombstones, page_counts = _active_candidates(items)
            counts.update(page_counts)
            tombstones.update(page_tombstones)
            if page_counts.get("merged") and not settings.pn_master_follow_merges:
                logger.info("PN 主数据 merged 墓碑 %s 条，仅计数不处理", page_counts["merged"])
            page_time = max(
                (_parse_version(item.get("version")) for item in items),
                key=lambda value: value or datetime.min.replace(tzinfo=UTC),
                default=None,
            )
            if page_time is not None and (max_seen is None or page_time > max_seen):
                max_seen = page_time

            linked = _linked_targets(sessions, list(candidates))
            counts["unlinked"] += len(set(candidates) - set(linked))
            pending = []
            for part_id, item in candidates.items():
                target = linked.get(part_id)
                if target is None:
                    continue
                _, local_version = target
                if local_version == item["version"]:
                    counts["unchanged"] += 1
                    continue
                pending.append(part_id)

            # 版本去重后仍可能有同 part 的多个变更：batch-get 返回当前详情，
            # 一次应用即可覆盖；按 part_id 去重后请求。
            details, missing = _fetch_details(provider, pending, actor_user)
            counts["missing"] += len(missing)
            now = now_utc()
            with sessions.begin() as session:
                for part_id, detail in details.items():
                    if detail.get("status") == "merged":
                        counts["merged"] += 1
                        target = detail.get("merged_into_id")
                        if type(target) is int and target > 0:
                            tombstones[part_id] = target
                        else:
                            counts["merged_unresolved"] += 1
                        continue
                    outcome = apply_detail(session, part_id, detail, now)
                    counts[outcome] += 1
                state_row = session.get(PnMasterSyncState, 1, with_for_update=True)
                if state_row is None:
                    state_row = PnMasterSyncState(id=1)
                    session.add(state_row)
                if items:
                    state_row.cursor = page_cursor
                    if max_seen is not None:
                        state_row.cursor_updated_at = max_seen
                state_row.last_run_at = now
                state_row.last_error = None
                session.flush()
            if settings.pn_master_follow_merges:
                for source_part_id, target_part_id in tombstones.items():
                    if source_part_id in followed:
                        continue
                    followed.add(source_part_id)
                    outcome = follow_merge(
                        sessions,
                        settings,
                        provider,
                        source_part_id=source_part_id,
                        target_part_id=target_part_id,
                        actor_user=actor_user,
                    )
                    counts[f"follow_{outcome}"] += 1
            pages += 1
            if not envelope.get("has_more"):
                break
            # 续页只能用上游 next_cursor；since 仅用于每轮首页。
            after, since = page_cursor, None
    except Exception as failure:  # noqa: BLE001 - CLI 需要把任何失败落到 last_error
        error = _safe_error(failure)
        if not isinstance(failure, PnMasterUnavailable):
            logger.warning("PN 主数据同步异常类别=%s", type(failure).__name__)
    if error is not None:
        _record_run(sessions, error=error)
    status = "failed" if error else ("completed" if pages else "current")
    return {
        "status": status,
        "pages": pages,
        "updated": counts.get("updated", 0),
        "unchanged": counts.get("unchanged", 0),
        "merged": counts.get("merged", 0),
        "unlinked": counts.get("unlinked", 0),
        "missing": counts.get("missing", 0),
        "skipped": counts.get("skipped", 0),
        "follow_merged": counts.get("follow_merged", 0),
        "follow_rebound": counts.get("follow_rebound", 0),
        "follow_conflict": counts.get("follow_conflict", 0),
        "follow_already": counts.get("follow_already", 0),
        "follow_skipped": counts.get("follow_skipped", 0),
        "error": error,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def _fetch_details(provider, part_ids: list[int], actor_user: str):
    by_id = {}
    missing = []
    unique_ids = list(dict.fromkeys(part_ids))
    for start in range(0, len(unique_ids), BATCH_LIMIT):
        chunk = unique_ids[start : start + BATCH_LIMIT]
        response = provider.batch_get(chunk, actor_user=actor_user)
        for detail in response["items"]:
            if detail["part_id"] in chunk:
                by_id[detail["part_id"]] = detail
        missing.extend(part_id for part_id in response["missing"] if part_id in chunk)
    return by_id, missing


def run_sync(
    sessions,
    settings: Settings,
    *,
    provider=None,
    max_pages: int | None = None,
    actor_user: str = ACTOR_USER,
) -> dict:
    """单实例增量同步；另一个进程持锁时返回 busy，不并发写同一水位。"""
    if provider is None:
        try:
            provider = build_pn_master_client(settings)
        except PnMasterNotConfigured as failure:
            return {"status": "unconfigured", "pages": 0, "error": str(failure)}
    with sessions() as lock_session:
        if not _advisory_lock(lock_session):
            return {"status": "busy", "pages": 0}
        try:
            return _run(
                sessions,
                settings,
                provider,
                max_pages=max_pages,
                actor_user=actor_user,
            )
        finally:
            lock_session.rollback()


def open_conflicts(sessions) -> list[dict]:
    """只读列出未解决的跟随合并冲突；不含凭据或其他业务字段。"""
    with sessions() as session:
        rows = session.scalars(
            select(PnMasterMergeConflict)
            .where(PnMasterMergeConflict.status == "open")
            .order_by(PnMasterMergeConflict.first_seen_at, PnMasterMergeConflict.id)
        ).all()
        return [
            {
                "source_part_id": row.source_part_id,
                "target_part_id": row.target_part_id,
                "reason": row.kind,
                "first_seen_at": row.first_seen_at.isoformat(),
                "last_seen_at": row.last_seen_at.isoformat(),
                "pn_id": str(row.pn_id) if row.pn_id is not None else None,
            }
            for row in rows
        ]


def main():
    parser = argparse.ArgumentParser(description="从主数据库增量同步 PN 资料快照")
    parser.add_argument("--once", action="store_true", help="只处理一页")
    parser.add_argument("--max-pages", type=int)
    parser.add_argument("--conflicts", action="store_true", help="只读列出未解决的跟随合并冲突")
    args = parser.parse_args()
    settings = get_settings()
    database = Database(settings)
    try:
        if args.conflicts:
            for row in open_conflicts(database.sessions):
                print(json.dumps(row, ensure_ascii=False, sort_keys=True))
            return
        max_pages = 1 if args.once else args.max_pages
        print(run_sync(database.sessions, settings, max_pages=max_pages))
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
