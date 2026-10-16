"""D-36 目录导入：消费 resale v1 整目录 /list，镜像主数据库商品身份。

每个主数据库 part 在商城存在为 0 库存商品（good/bad 两条 SKU）；墓碑只
镜像映射，不搬库存、不建别名合并、不写数量流水、不排研究任务。网络请求
在数据库事务之外，每页一个本地事务；应用必须幂等（契约 §4 一致性边界）。
契约：docs/integrations/resale-catalog-v1-list.md。
"""

import argparse
import logging
import time
import traceback
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text

from app.catalog_import_models import (
    CatalogImportConflict,
    CatalogImportRun,
    CatalogImportState,
    CatalogPartLink,
)
from app.config import Settings, get_settings
from app.db import Database
from app.models import PN, Image, ImportRow, StockTxn, User, now_utc
from app.services.catalog import refresh_catalog
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog, snapshot_fields
from app.services.pn import itsp_vcode_base, normalize_pn, provision_catalog_pn

logger = logging.getLogger(__name__)

NAMESPACE = "itsp"
ACTOR_USERNAME = "itsp-catalog"
# 与 NocoDB PROJECTION_LOCK 等既有顾问锁错开的独立键（ASCII "CATIMPRT"）。
IMPORT_LOCK_KEY = 0x434154494D505254
# 500 行/页时足以覆盖千万行目录；超出视为上游分页异常，拒绝无限遍历。
SAFE_PAGE_LIMIT = 10_000


class PageContractError(Exception):
    """/list 信封违反契约分页语义；整页不落库、不推进水位。"""


class _StaleCursor(Exception):
    """页面拿到后水位被并发推进；放弃本页，重读游标继续。"""


def _advisory_lock(session):
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IMPORT_LOCK_KEY})


def _ensure_actor(session) -> User:
    """导入专用系统账号 get-or-create；不可登录（password_hash="!"）。"""
    actor = session.scalar(select(User).where(User.username == ACTOR_USERNAME))
    if actor is None:
        actor = User(
            username=ACTOR_USERNAME,
            display_name="目录同步",
            role="user",
            active=False,
            password_hash="!",
        )
        session.add(actor)
        session.flush()
    return actor


def _is_pure_shell(session, pn, actor_id) -> bool:
    """纯目录壳：导入自建、未被人工合并、恰好两条零库存 SKU 且无业务引用。"""
    if pn.created_by != actor_id or pn.merged_into_id is not None:
        return False
    skus = list(pn.skus)
    if len(skus) != 2 or any(sku.qty_on_hand != 0 for sku in skus):
        return False
    sku_ids = [sku.id for sku in skus]
    if session.scalar(select(StockTxn.id).where(StockTxn.sku_id.in_(sku_ids)).limit(1)):
        return False
    if session.scalar(select(ImportRow.id).where(ImportRow.sku_id.in_(sku_ids)).limit(1)):
        return False
    if pn.ordered_pns or pn.manual_catalog:
        return False
    return not session.scalar(select(Image.id).where(Image.pn_id == pn.id).limit(1))


def _record_conflict(session, part_id, kind, detail, now, counts) -> bool:
    """按（来源,part,类别）幂等留档；返回是否新写。不包含任何凭据。"""
    row = session.scalar(
        select(CatalogImportConflict).where(
            CatalogImportConflict.source_namespace == NAMESPACE,
            CatalogImportConflict.part_id == part_id,
            CatalogImportConflict.kind == kind,
        )
    )
    if row is None:
        session.add(
            CatalogImportConflict(
                source_namespace=NAMESPACE,
                part_id=part_id,
                kind=kind,
                detail=detail or {},
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        counts["conflict"] += 1
        return True
    row.detail = detail or {}
    row.last_seen_at = now
    if row.status != "open":
        row.status = "open"
    return False


def _resolve_conflicts(session, part_id, now):
    for row in session.scalars(
        select(CatalogImportConflict).where(
            CatalogImportConflict.source_namespace == NAMESPACE,
            CatalogImportConflict.part_id == part_id,
            CatalogImportConflict.status == "open",
        )
    ):
        row.status = "resolved"
        row.last_seen_at = now


def _parse_upstream_time(value):
    """只接受带时区的 ISO 8601；其余按缺失处理，不猜时间。"""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _prefetch_page(session, items):
    """单页批量预取映射、快照身份与号码候选，避免逐行 JSONB 扫描全表。"""
    valid = [entry for entry in items if type(entry.get("partId")) is int and entry["partId"] >= 1]
    ids = sorted({entry["partId"] for entry in valid})
    links = {
        link.part_id: link
        for link in session.scalars(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == NAMESPACE,
                CatalogPartLink.part_id.in_(ids),
            )
        )
    }
    candidates = {}
    for pn_id, raw_part in session.execute(
        select(PN.id, PN.itsp_snapshot["part_id"].as_string()).where(
            PN.itsp_snapshot["status"].as_string() == "exact",
            PN.itsp_snapshot["part_id"].as_string().in_([str(part) for part in ids]),
        )
    ).all():
        try:
            candidates.setdefault(int(raw_part), []).append(pn_id)
        except (TypeError, ValueError):
            continue
    norms = set()
    for entry in valid:
        pn_std = entry.get("pnStd")
        if isinstance(pn_std, str):
            normalized = normalize_pn(pn_std.strip())
            if normalized and len(normalized) <= 256:
                norms.add(normalized)
    norm_matches = {}
    if norms:
        for pn_id, norm in session.execute(
            select(PN.id, PN.pn_norm).where(PN.pn_norm.in_(norms))
        ).all():
            norm_matches.setdefault(norm, []).append(pn_id)
    return links, candidates, norm_matches


def _prelock_page_pns(session, links, candidates, norm_matches) -> dict:
    """按 PN.id 升序一次性锁定本页可能触碰的全部既有 PN 行。

    人工合并（alias_merges）按 PN.id 升序锁两行；页事务同样按 id 升序
    先取全锁，再按 partId 序应用，两者锁序一致，消除死锁窗口。
    """
    lock_ids = set()
    for link in links.values():
        if link.pn_id is not None:
            lock_ids.add(link.pn_id)
    for pn_ids in candidates.values():
        lock_ids.update(pn_ids)
    for pn_ids in norm_matches.values():
        lock_ids.update(pn_ids)
    if not lock_ids:
        return {}
    return {
        pn.id: pn
        for pn in session.scalars(
            select(PN).where(PN.id.in_(lock_ids)).order_by(PN.id).with_for_update()
        )
    }


def _locked_pn(session, locked, pn_id):
    """预锁表内取行；极少数未预锁的引用就地补锁，保持持有到页提交。"""
    pn = locked.get(pn_id)
    if pn is None and pn_id is not None:
        pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update())
        if pn is not None:
            locked[pn.id] = pn
    return pn


def _snapshot_locked(locked, part_id, candidates):
    """在已锁行里复核快照身份：并发改写快照后不再指向该 part 的行不采用。"""
    for pn_id in sorted(candidates.get(part_id, [])):
        pn = locked.get(pn_id)
        if pn is None:
            continue
        snapshot = pn.itsp_snapshot or {}
        if snapshot.get("status") == "exact" and snapshot.get("part_id") == part_id:
            return pn
    return None


def _vcode_conflict_exists(session, normalized) -> bool:
    """商城已有 PN 去掉 V 码后等于上游 pnStd 时不自动建号，转人工确认。"""
    prefix = (normalized + " ").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = session.execute(
        select(PN.pn_norm)
        .where(PN.pn_norm.collate("C").like(f"{prefix}%", escape="\\"))
        .limit(1000)
    )
    return any(itsp_vcode_base(row[0]) == normalized for row in rows)


def _pn_binding(session, pn_id, part_id):
    """PN 已被其他 part 占用时返回那条映射，否则 None。"""
    binding = session.scalar(select(CatalogPartLink).where(CatalogPartLink.pn_id == pn_id))
    if binding is not None and binding.part_id != part_id:
        return binding
    return None


def _build_snapshot(item, pn, part_id, now) -> dict:
    """由 /list 行构造本地快照；保留 /snapshots 路径的时间与销售聚合口径。

    导入不覆盖 checked_at/attempted_at/fetch_started_at（那是 /snapshots 刷新
    的调度状态）；销售聚合仅在 part_id 与 pn_norm 都对得上时沿用，否则清空。
    """
    fields, details = snapshot_fields(item)
    previous = pn.itsp_snapshot or {}
    preserved = {
        key: previous[key]
        for key in ("checked_at", "attempted_at", "fetch_started_at")
        if key in previous
    }
    if (
        previous.get("part_id") == part_id
        and previous.get("sales_record_count_pn_norm") == pn.pn_norm
    ):
        for key in (
            "sales_record_count",
            "sales_record_count_as_of",
            "sales_record_count_part_id",
            "sales_record_count_pn_norm",
        ):
            if key in previous:
                preserved[key] = previous[key]
    else:
        # 身份对不上时无法证明归属；清空而不是沿用或猜零。
        preserved.update({"sales_record_count": None, "sales_record_count_as_of": None})
    locked = item.get("lockedFields")
    return {
        "status": "exact",
        "part_id": part_id,
        "pn": item["pnStd"],
        "upstream_updated_at": item.get("updatedAt"),
        "needs_review": bool(item.get("needsReview")),
        "is_excluded": bool(item.get("isExcluded")),
        "machine_or_part": (
            item["machineOrPart"].strip()[:100]
            if isinstance(item.get("machineOrPart"), str)
            else None
        ),
        "unit": (item["unit"].strip()[:100] if isinstance(item.get("unit"), str) else None),
        "locked_fields": (
            [str(field)[:100] for field in item["lockedFields"] if isinstance(field, str)][:50]
            if isinstance(locked, list)
            else []
        ),
        "list_seen_at": now.isoformat(),
        "fields": fields,
        "spec_details": details,
        **preserved,
    }


def _link_upsert(
    session, part_id, pn_std, upstream_at, now, pn_id=None, status="active", merged_into=None
):
    link = session.get(CatalogPartLink, {"source_namespace": NAMESPACE, "part_id": part_id})
    if link is None:
        link = CatalogPartLink(
            source_namespace=NAMESPACE,
            part_id=part_id,
            pn_std=pn_std[:256],
            status=status,
            pn_id=pn_id,
            merged_into_part_id=merged_into,
            upstream_updated_at=upstream_at,
            last_seen_at=now,
        )
        session.add(link)
    else:
        link.pn_std = pn_std[:256]
        link.status = status
        if pn_id is not None:
            link.pn_id = pn_id
        link.merged_into_part_id = merged_into
        link.upstream_updated_at = upstream_at
        link.last_seen_at = now
    return link


def _apply_active(
    session, item, part_id, link, page_snapshot, page_norms, locked, actor, counts, now
):
    pn_std = item["pnStd"]
    upstream_at = _parse_upstream_time(item.get("updatedAt")) or now
    normalized = normalize_pn(pn_std)
    pn, source = None, None
    if link is not None and link.pn_id is not None:
        pn = _locked_pn(session, locked, link.pn_id)
        if pn is not None:
            source = "link"
    if pn is None:
        pn = _snapshot_locked(locked, part_id, page_snapshot)
        if pn is not None:
            source = "snapshot"
    if pn is None and page_norms:
        for pn_id in sorted(page_norms.get(normalized, [])):
            pn = _locked_pn(session, locked, pn_id)
            if pn is not None:
                source = "norm"
                break
    if pn is None:
        if _vcode_conflict_exists(session, normalized):
            _record_conflict(
                session, part_id, "vcode_candidate", {"pn_std": pn_std[:256]}, now, counts
            )
            _link_upsert(session, part_id, pn_std, upstream_at, now, pn_id=None, status="active")
            counts["skipped"] += 1
            return
        pn, outcome = provision_catalog_pn(session, pn_std, actor.id)
        if outcome in {"exists_active", "exists_merged"}:
            # 与人工建号竞争的极端时序：号码已存在，按既有商品处理。
            source = "race"
        else:
            source = "provision"
    if pn.merged_into_id is not None:
        # 商城侧该 PN 已被人工合并：不抢身份、不把映射让给合并目标，转人工。
        _record_conflict(
            session,
            part_id,
            "shop_already_merged",
            {"pn_norm": pn.pn_norm[:256], "pn_id": str(pn.id)},
            now,
            counts,
        )
        link = _link_upsert(session, part_id, pn_std, upstream_at, now, pn_id=None, status="active")
        link.pn_id = None
        counts["skipped"] += 1
        return
    if source not in {"link", "provision"}:
        binding = _pn_binding(session, pn.id, part_id)
        if binding is not None:
            _record_conflict(
                session,
                part_id,
                "identity_occupied",
                {"pn_id": str(pn.id), "occupied_part_id": binding.part_id},
                now,
                counts,
            )
            _link_upsert(session, part_id, pn_std, upstream_at, now, pn_id=None, status="active")
            counts["skipped"] += 1
            return
    clean = True
    if pn.pn_norm != normalized:
        # 主数据库改名：只有导入自建的纯目录壳跟随改名，其余转人工。
        if _is_pure_shell(session, pn, actor.id):
            if session.scalar(select(PN.id).where(PN.pn_norm == normalized)) is not None:
                _record_conflict(
                    session, part_id, "rename_occupied", {"pn_std": pn_std[:256]}, now, counts
                )
                clean = False
            else:
                pn.pn_norm = normalized
                pn.pn_display = pn_std
        else:
            _record_conflict(
                session,
                part_id,
                "rename_has_history",
                {"pn_norm": pn.pn_norm[:256], "pn_std": pn_std[:256]},
                now,
                counts,
            )
            clean = False
    if not pn.catalog_active:
        pn.catalog_active = True
    pn.itsp_snapshot = _build_snapshot(item, pn, part_id, now)
    refresh_catalog(session, pn)
    was_merged = link is not None and link.status == "merged"
    _link_upsert(session, part_id, pn_std, upstream_at, now, pn_id=pn.id, status="active")
    if link is None:
        counts["created" if source == "provision" else "bound"] += 1
    elif was_merged or source == "link":
        counts["updated"] += 1
    else:
        counts["bound"] += 1
    if clean:
        _resolve_conflicts(session, part_id, now)


def _apply_merged(
    session, item, part_id, link, page_snapshot, page_norms, locked, actor, counts, now
):
    pn_std = item["pnStd"]
    upstream_at = _parse_upstream_time(item.get("updatedAt")) or now
    merged_into = item.get("mergedIntoId")
    if type(merged_into) is not int or merged_into < 1:
        # 契约 §3：merged 行 mergedIntoId 必为正整数；缺失或非法按无效行留档跳过。
        _record_conflict(
            session, part_id, "invalid_item", {"reason": "mergedIntoId 无效"}, now, counts
        )
        counts["skipped"] += 1
        return
    clean = True
    if merged_into == part_id:
        _record_conflict(session, part_id, "tombstone_not_root", {"reason": "self"}, now, counts)
        clean = False
    elif merged_into is not None:
        target = session.get(
            CatalogPartLink, {"source_namespace": NAMESPACE, "part_id": merged_into}
        )
        if target is not None and target.status == "merged":
            # 上游只承诺一跳；指到另一个墓碑时不猜根，转人工确认。
            _record_conflict(
                session,
                part_id,
                "tombstone_not_root",
                {"merged_into_part_id": merged_into},
                now,
                counts,
            )
            clean = False
    pn, source = None, None
    if link is not None and link.pn_id is not None:
        pn = _locked_pn(session, locked, link.pn_id)
        if pn is not None:
            source = "link"
    if pn is None:
        pn = _snapshot_locked(locked, part_id, page_snapshot)
        if pn is not None:
            source = "snapshot"
    if pn is None and page_norms:
        normalized = normalize_pn(pn_std)
        for pn_id in sorted(page_norms.get(normalized, [])):
            pn = _locked_pn(session, locked, pn_id)
            if pn is not None:
                source = "norm"
                break
    if pn is not None and source != "link":
        binding = _pn_binding(session, pn.id, part_id)
        if binding is not None:
            _record_conflict(
                session,
                part_id,
                "identity_occupied",
                {"pn_id": str(pn.id), "occupied_part_id": binding.part_id},
                now,
                counts,
            )
            clean = False
            pn = None
    if pn is not None:
        if _is_pure_shell(session, pn, actor.id):
            # 墓碑对纯目录壳可逆下架；有业务引用的商品保持上架转人工。
            if pn.catalog_active:
                pn.catalog_active = False
                counts["deactivated"] += 1
        else:
            _record_conflict(
                session,
                part_id,
                "tombstone_existing",
                {"pn_id": str(pn.id), "pn_norm": pn.pn_norm[:256]},
                now,
                counts,
            )
            clean = False
    if link is None or link.status != "merged":
        counts["tombstone"] += 1
    _link_upsert(
        session,
        part_id,
        pn_std,
        upstream_at,
        now,
        pn_id=pn.id if pn is not None else None,
        status="merged",
        merged_into=merged_into,
    )
    if clean:
        _resolve_conflicts(session, part_id, now)


def _apply_item(session, item, actor, counts, now, page_links, page_snapshot, page_norms, locked):
    part_id = item.get("partId")
    pn_std = item.get("pnStd")
    status = item.get("status")
    normalized = normalize_pn(pn_std) if isinstance(pn_std, str) else ""
    if (
        type(part_id) is not int
        or part_id < 1
        or not normalized
        or len(normalized) > 256
        or status not in {"active", "merged"}
    ):
        # 无有效 partId 时以 0 占位留档；detail 只含原因类别，不含凭据。
        _record_conflict(
            session,
            part_id if type(part_id) is int and part_id >= 1 else 0,
            "invalid_item",
            {"reason": "partId/pnStd/status 无效"},
            now,
            counts,
        )
        counts["skipped"] += 1
        return
    item = {**item, "pnStd": pn_std.strip()}
    link = page_links.get(part_id) or session.get(
        CatalogPartLink, {"source_namespace": NAMESPACE, "part_id": part_id}
    )
    if status == "merged":
        _apply_merged(
            session, item, part_id, link, page_snapshot, page_norms, locked, actor, counts, now
        )
    else:
        _apply_active(
            session, item, part_id, link, page_snapshot, page_norms, locked, actor, counts, now
        )


def _apply_page(sessions, envelope, cursor_sent, run_id, mode) -> tuple[Counter, bool]:
    """单页一个事务：顾问锁内复核水位，幂等应用并推进游标。"""
    items = envelope["items"]
    has_more = envelope["hasMore"]
    next_cursor = envelope["nextCursor"]
    counts = Counter()
    now = now_utc()
    with sessions.begin() as session:
        _advisory_lock(session)
        state = session.scalar(
            select(CatalogImportState)
            .where(CatalogImportState.source_namespace == NAMESPACE)
            .with_for_update()
        )
        if state is None or state.cursor != cursor_sent:
            raise _StaleCursor()
        if items and next_cursor == cursor_sent:
            # 契约 §2：keyset 非空页末行游标必大于请求游标；相等即上游
            # 重放/异常，继续消费只会无限重复同一页，整轮失败不推进水位。
            raise PageContractError("非空页 nextCursor 未前进，疑似上游重放")
        actor = _ensure_actor(session)
        page_links, page_snapshot, page_norms = _prefetch_page(session, items)
        locked = _prelock_page_pns(session, page_links, page_snapshot, page_norms)
        for item in sorted(
            items, key=lambda entry: entry.get("partId") if type(entry.get("partId")) is int else 0
        ):
            _apply_item(
                session, item, actor, counts, now, page_links, page_snapshot, page_norms, locked
            )
        if items:
            # 契约：非空页 nextCursor 恒非空；空页保留原水位。
            state.cursor = next_cursor
            state.updated_at = now
        if not has_more and mode == "full":
            _reconcile_tombstone_targets(session, now, counts)
            state.last_full_pass_completed_at = now
            state.updated_at = now
        run = session.get(CatalogImportRun, run_id)
        run.pages += 1
        for key in (
            "created",
            "bound",
            "updated",
            "tombstone",
            "deactivated",
            "conflict",
            "skipped",
        ):
            setattr(run, f"{key}_count", getattr(run, f"{key}_count") + counts.get(key, 0))
    return counts, not has_more


def _reconcile_tombstone_targets(session, now, counts):
    """完整遍历收尾：墓碑指向的 part 从未以 active 出现的，转人工确认。

    页内按 partId 序应用时，指向同页更靠后或本轮稍后 part 的墓碑当时查不到
    目标映射；/list 是整目录，遍历结束后目标仍无 active 映射即一跳断裂，
    最长延迟到此收口，不再等 24 小时对账才发现。
    """
    active_parts = (
        select(CatalogPartLink.part_id).where(
            CatalogPartLink.source_namespace == NAMESPACE,
            CatalogPartLink.status == "active",
        )
    ).scalar_subquery()
    broken = session.execute(
        select(CatalogPartLink.part_id, CatalogPartLink.merged_into_part_id).where(
            CatalogPartLink.source_namespace == NAMESPACE,
            CatalogPartLink.status == "merged",
            CatalogPartLink.merged_into_part_id.isnot(None),
            CatalogPartLink.merged_into_part_id.not_in(active_parts),
        )
    ).all()
    for part_id, target in broken:
        _record_conflict(
            session, part_id, "tombstone_not_root", {"merged_into_part_id": target}, now, counts
        )


def _safe_error(failure) -> str:
    """run 留档与 CLI 输出会被直接查看；只放行本层固定文案，防 PN 明文外泄。

    数据库约束冲突等第三方异常文本可能内嵌键值；此类只记异常类别，
    完整栈只进服务器日志。
    """
    if isinstance(failure, (PageContractError, CatalogUnavailable)):
        return str(failure) or type(failure).__name__
    return type(failure).__name__


def _validate_page(envelope):
    items = envelope["items"]
    has_more = envelope["hasMore"]
    next_cursor = envelope["nextCursor"]
    if items:
        if not next_cursor:
            raise PageContractError("非空页缺少 nextCursor")
    elif has_more:
        raise PageContractError("空页不允许 hasMore=true")
    elif next_cursor is not None:
        raise PageContractError("空页 nextCursor 必须为 null")


def _read_cursor(sessions) -> str | None:
    with sessions() as session:
        state = session.scalar(
            select(CatalogImportState).where(CatalogImportState.source_namespace == NAMESPACE)
        )
        return state.cursor if state is not None else None


def _full_pass_in_progress(state) -> bool:
    return state.full_pass_started_at is not None and (
        state.last_full_pass_completed_at is None
        or state.last_full_pass_completed_at < state.full_pass_started_at
    )


def _full_pass_due(state, settings, now) -> bool:
    """上一轮全量未完成或已到期则继续/开新一轮；契约 §4 要求定期完整遍历。"""
    if state is None or _full_pass_in_progress(state):
        return True
    finished = state.last_full_pass_completed_at
    return finished is None or now - finished >= timedelta(
        hours=settings.catalog_import_full_rescan_hours
    )


def _current_mode(sessions, settings) -> str:
    with sessions() as session:
        state = session.scalar(
            select(CatalogImportState).where(CatalogImportState.source_namespace == NAMESPACE)
        )
        if state is not None and not _full_pass_due(state, settings, now_utc()):
            return "incremental"
        return "full"


def _begin_pass(sessions, settings) -> str:
    """决定本轮全量或增量；新一轮全量重置游标，进行中的全量从原水位继续。"""
    now = now_utc()
    with sessions.begin() as session:
        _advisory_lock(session)
        state = session.scalar(
            select(CatalogImportState)
            .where(CatalogImportState.source_namespace == NAMESPACE)
            .with_for_update()
        )
        if state is None:
            session.add(
                CatalogImportState(
                    source_namespace=NAMESPACE,
                    cursor=None,
                    updated_at=now,
                    full_pass_started_at=now,
                )
            )
            return "full"
        if _full_pass_in_progress(state):
            return "full"
        if _full_pass_due(state, settings, now):
            state.cursor = None
            state.full_pass_started_at = now
            state.updated_at = now
            return "full"
        return "incremental"


def run_import(
    sessions, settings: Settings, *, provider=None, max_pages=None, dry_run=False
) -> dict:
    """按水位拉取并应用 /list 页；失败整轮标记 failed，不吞契约错误。"""
    started = time.monotonic()
    if provider is None and (
        not settings.itsp_catalog_url or not settings.itsp_catalog_token.get_secret_value()
    ):
        return {"status": "unconfigured", "pages": 0}
    provider = provider or ItspCatalog(
        str(settings.itsp_catalog_url),
        settings.itsp_catalog_token.get_secret_value(),
        list_max_bytes=settings.catalog_import_max_bytes,
    )
    mode = _current_mode(sessions, settings) if dry_run else _begin_pass(sessions, settings)
    counts = Counter()
    pages, error, run_id = 0, None, None
    if not dry_run:
        with sessions.begin() as session:
            run = CatalogImportRun(
                source_namespace=NAMESPACE,
                mode=mode,
                status="running",
                started_at=now_utc(),
            )
            session.add(run)
            session.flush()
            run_id = run.id
    try:
        retries = 0
        dry_cursor = None  # 干跑不写库，水位只在本地推进，避免重复拉取同一页。
        while max_pages is None or pages < max_pages:
            if pages >= SAFE_PAGE_LIMIT:
                raise PageContractError("页数超出安全上限，疑似上游分页异常")
            cursor = dry_cursor if dry_run else _read_cursor(sessions)
            envelope = provider.list_parts(cursor, settings.catalog_import_page_size)
            _validate_page(envelope)
            if dry_run:
                pages += 1
                counts["items"] += len(envelope["items"])
                if not envelope["hasMore"]:
                    break
                if envelope["nextCursor"] == cursor:
                    raise PageContractError("非空页 nextCursor 未前进，疑似上游重放")
                dry_cursor = envelope["nextCursor"]
                continue
            try:
                applied, pass_ended = _apply_page(sessions, envelope, cursor, run_id, mode)
            except _StaleCursor:
                retries += 1
                if retries > 3:
                    raise PageContractError("导入游标竞争未收敛") from None
                continue
            retries = 0
            pages += 1
            counts += applied
            if pass_ended:
                break
    except Exception as failure:
        error = _safe_error(failure)
        if not isinstance(failure, (PageContractError, CatalogUnavailable)):
            logger.warning(
                "目录导入异常类别=%s\n%s", type(failure).__name__, traceback.format_exc()
            )
    if not dry_run:
        with sessions.begin() as session:
            run = session.get(CatalogImportRun, run_id)
            run.status = "failed" if error else "completed"
            run.pages = pages
            for key in (
                "created",
                "bound",
                "updated",
                "tombstone",
                "deactivated",
                "conflict",
                "skipped",
            ):
                setattr(run, f"{key}_count", counts.get(key, 0))
            run.error = error
            run.finished_at = now_utc()
    status = "failed" if error else ("completed" if pages else "current")
    counters = ("created", "bound", "updated", "tombstone", "deactivated", "conflict", "skipped")
    result = {
        "status": status,
        "mode": mode,
        "pages": pages,
        **{f"{key}_count": counts.get(key, 0) for key in counters},
        "error": error,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
    if dry_run:
        # 干跑不落库；只额外报告拉到的行数，便于验收对账。
        result["items_count"] = counts.get("items", 0)
    return result


def conflict_report(sessions) -> dict:
    """open 冲突按类别计数；只输出计数，不含 PN 或凭据。"""
    with sessions() as session:
        rows = session.execute(
            select(CatalogImportConflict.kind, func.count())
            .where(
                CatalogImportConflict.source_namespace == NAMESPACE,
                CatalogImportConflict.status == "open",
            )
            .group_by(CatalogImportConflict.kind)
        ).all()
    return {kind: count for kind, count in rows}


def main():
    parser = argparse.ArgumentParser(description="同步主数据库整目录到商城（resale v1 /list）")
    parser.add_argument("--once", action="store_true", help="只处理一页")
    parser.add_argument("--max-pages", type=int, help="本轮最多处理页数；0 表示只看报告")
    parser.add_argument("--dry-run", action="store_true", help="只拉取并校验，不写数据库")
    parser.add_argument("--report", action="store_true", help="输出 open 冲突按类别计数")
    args = parser.parse_args()
    settings = get_settings()
    database = Database(settings)
    try:
        if args.report:
            print(conflict_report(database.sessions))
        max_pages = 1 if args.once else args.max_pages
        if args.dry_run or max_pages is None or max_pages > 0:
            print(
                run_import(
                    database.sessions,
                    settings,
                    max_pages=max_pages,
                    dry_run=args.dry_run,
                )
            )
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
