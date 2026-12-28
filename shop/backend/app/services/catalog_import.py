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
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, event, func, insert, or_, select, update
from sqlalchemy.sql.operators import ge, lt

from app.catalog_import_models import (
    CatalogImportConflict,
    CatalogImportRun,
    CatalogImportState,
    CatalogPartLink,
)
from app.config import Settings, get_settings
from app.db import Database
from app.models import PN, SKU, Image, ImportRow, StockTxn, User, now_utc
from app.nocodb_bridge_models import NocoProjectionDirty
from app.services.catalog import _project_catalog, refresh_catalog
from app.services.catalog_mirror import (
    MIRROR_LOCK_KEY,
    lock_mirror,
    older_than_mirror,
    parse_source_version,
)
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog, snapshot_fields
from app.services.pn import itsp_vcode_base, normalize_pn, provision_catalog_pn
from app.stock_guard import has_warehouse_binding

logger = logging.getLogger(__name__)

NAMESPACE = "itsp"
ACTOR_USERNAME = "itsp-catalog"
# 与 NocoDB PROJECTION_LOCK 等既有顾问锁错开的独立键（ASCII "CATIMPRT"）。
IMPORT_LOCK_KEY = MIRROR_LOCK_KEY
# 500 行/页时足以覆盖千万行目录；超出视为上游分页异常，拒绝无限遍历。
SAFE_PAGE_LIMIT = 10_000


class PageContractError(Exception):
    """/list 信封违反契约分页语义；整页不落库、不推进水位。"""


class _StaleCursor(Exception):
    """页面拿到后水位被并发推进；放弃本页，重读游标继续。"""


class _SupersededPass(Exception):
    """取数期间该轮全扫已结束或被新一轮替代，旧页不得推进新一轮。"""


@contextmanager
def _page_budget(session, deadline):
    """有界调度页：每条 SQL 使用剩余墙时，超时整页回滚。"""
    if deadline is None:
        yield
        return
    connection = session.connection()

    def budget(_conn, cursor, _statement, _parameters, _context, _many):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PageContractError("目录同步本轮时间预算已用尽")
        milliseconds = max(1, min(5000, int(remaining * 1000)))
        cursor.execute(f"SET LOCAL statement_timeout = '{milliseconds}ms'")
        cursor.execute("SET LOCAL lock_timeout = '2000ms'")

    event.listen(connection, "before_cursor_execute", budget)
    try:
        yield
        # Session.begin 在退出时才自动 flush；必须在移除预算钩子前落完页内写入。
        session.flush()
    finally:
        event.remove(connection, "before_cursor_execute", budget)


def _advisory_lock(session):
    lock_mirror(session)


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
    if has_warehouse_binding(session, pn.id):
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


MERGE_CONFLICT_KINDS = ("tombstone_existing", "shop_already_merged")


def resolve_merge_conflicts(session, part_id, now):
    """只清结合并跟随相关的两类冲突；其他类别保持原状。"""
    result = session.execute(
        update(CatalogImportConflict)
        .where(
            CatalogImportConflict.source_namespace == NAMESPACE,
            CatalogImportConflict.part_id == part_id,
            CatalogImportConflict.kind.in_(MERGE_CONFLICT_KINDS),
            CatalogImportConflict.status == "open",
        )
        .values(status="resolved", last_seen_at=now)
    )
    return result.rowcount


def _parse_upstream_time(value):
    return parse_source_version(value)


def _prefetch_page(session, items):
    """单页批量预取映射、快照身份、号码候选与未清结冲突，避免逐行查询。"""
    valid = [entry for entry in items if type(entry.get("partId")) is int and entry["partId"] >= 1]
    ids = sorted({entry["partId"] for entry in valid})
    # 墓碑的 mergedIntoId 目标也预取映射：一跳断裂检查按页取，不再逐行 get。
    targets = {
        entry["mergedIntoId"]
        for entry in valid
        if entry.get("status") == "merged" and type(entry.get("mergedIntoId")) is int
    }
    links = {
        link.part_id: link
        for link in session.scalars(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == NAMESPACE,
                CatalogPartLink.part_id.in_(sorted(set(ids) | targets)),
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
    # 候选 PN 的既有占用映射一并预取，_pn_binding 免逐行查询。
    bound_ids = {pn_id for group in candidates.values() for pn_id in group}
    bound_ids.update(pn_id for group in norm_matches.values() for pn_id in group)
    bindings = {}
    if bound_ids:
        bindings = {
            link.pn_id: link
            for link in session.scalars(
                select(CatalogPartLink).where(
                    CatalogPartLink.source_namespace == NAMESPACE,
                    CatalogPartLink.pn_id.in_(bound_ids),
                )
            )
        }
    # 带未清结冲突的行不得按未变化跳过：跳过只刷 last_seen_at，既不刷新冲突
    # 时间也不复核清结条件（如人工重新上架），冲突会冻结；逐行应用两件事都做。
    open_conflicts = (
        set(
            session.scalars(
                select(CatalogImportConflict.part_id).where(
                    CatalogImportConflict.source_namespace == NAMESPACE,
                    CatalogImportConflict.part_id.in_(ids),
                    CatalogImportConflict.status == "open",
                )
            )
        )
        if ids
        else set()
    )
    return links, candidates, norm_matches, bindings, open_conflicts


class _PageContext:
    """单页共享的预取结果与批量化累积器；随页事务生灭，不跨页复用。"""

    def __init__(
        self, links, snapshot, norms, bindings, vcode_conflicts, risky_norms, open_conflicts
    ):
        self.links = links  # part_id -> CatalogPartLink（含墓碑目标 part）
        self.snapshot = snapshot  # part_id -> [PN.id]（itsp_snapshot 命中）
        self.norms = norms  # pn_norm -> [PN.id]
        self.bindings = bindings  # pn_id -> CatalogPartLink（号码占用预取）
        self.open_conflicts = open_conflicts  # 带未清结冲突的 part_id（不得按未变化跳过）
        self.vcode_conflicts = vcode_conflicts  # 页首批量判定的 V 码冲突号码集
        self.risky_norms = risky_norms  # 页内互为 V 码基、须逐行实查的号码集
        self.clean: dict[int, bool] = {}  # part_id -> 末次应用是否干净（页尾批量清结）
        self.unchanged: list[int] = []  # 未变化行：页尾批量刷 last_seen_at
        self.shell_ids: set = set()  # 纯目录壳 PN：页尾删除其 NocoDB dirty 事件


def _vcode_conflict_batch(session, normalized_list) -> set:
    """按页批量 V 码候选检查；返回与既有 PN 构成 V 码冲突的 normalized 集合。

    与逐行 _vcode_conflict_exists 同口径（号码以 normalized 加空格开头后按
    itsp_vcode_base 归一比较）。LIKE 前缀改写为 C 序区间 [norm+" ", norm+"!")：
    命中集合与转义 LIKE 完全一致，且规划器对每块稳定走 ix_pn_norm_c_id 的
    BitmapOr；实测 OR 分支超过约 50 个会退化成整表扫描，块大小据此取 50。
    命中数达到查询上限时退回逐前缀查询，保留原 LIMIT 1000 截断语义。
    """
    wanted = {value for value in normalized_list if value}
    pairs = sorted((value + " ", value + "!", value) for value in wanted)
    conflicts = set()
    for start in range(0, len(pairs), 50):
        chunk = pairs[start : start + 50]
        chunk_wanted = {value for _, _, value in chunk}
        rows = session.execute(
            select(PN.pn_norm)
            .where(
                or_(
                    *(
                        ge(PN.pn_norm.collate("C"), low) & lt(PN.pn_norm.collate("C"), high)
                        for low, high, _ in chunk
                    )
                )
            )
            .limit(10_000)
        ).all()
        if len(rows) >= 10_000:
            # 极端同前缀命中超出批量上限：退回逐行判定，不改变截断口径。
            conflicts.update(
                value for value in chunk_wanted if _vcode_conflict_exists(session, value)
            )
            continue
        conflicts.update(
            base for base in (itsp_vcode_base(row[0]) for row in rows) if base in chunk_wanted
        )
    return conflicts


def _page_vcode_context(session, items):
    """页首批量 V 码判定：整页一次查齐；页内互为 V 码基的号码逐行实查。

    逐行兜底的原因：同页更早应用的新建/改名行 autoflush 后即可被 LIKE 命中，
    批量预查发生在应用之前看不到它们；库内既有行在页事务内不变，批量可见。
    """
    ordered = []
    seen_parts = set()
    for entry in sorted(
        items, key=lambda value: value.get("partId") if type(value.get("partId")) is int else 0
    ):
        part_id = entry.get("partId")
        if type(part_id) is not int or part_id < 1 or part_id in seen_parts:
            continue
        seen_parts.add(part_id)
        pn_std = entry.get("pnStd")
        if isinstance(pn_std, str):
            normalized = normalize_pn(pn_std.strip())
            if normalized and len(normalized) <= 256:
                ordered.append(normalized)
    seen_bases = set()
    risky = set()
    for normalized in ordered:
        if normalized in seen_bases:
            risky.add(normalized)
        base = itsp_vcode_base(normalized)
        if base:
            seen_bases.add(base)
    unknown = [normalized for normalized in ordered if normalized not in risky]
    return _vcode_conflict_batch(session, unknown), risky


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


def _pn_binding(session, pn_id, part_id, bindings=None):
    """PN 已被其他 part 占用时返回那条映射，否则 None。

    页级预取的占用映射优先；未命中再查库（覆盖页内新建的绑定）。
    """
    binding = (bindings or {}).get(pn_id)
    if binding is None:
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
    session,
    page,
    part_id,
    pn_std,
    upstream_at,
    now,
    pn_id=None,
    status="active",
    merged_into=None,
    link=None,
):
    """link 为页预取结果（None 即确证不存在：页事务独占导入锁，无人并发建映射）。

    写回 page.links 后再返回：同页后续行（重复 partId、页内更早墓碑作目标）
    依赖它看到本页刚应用的映射，否则会当映射不存在而重复插入主键冲突。
    """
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
    page.links[part_id] = link
    return link


def _apply_active(session, item, part_id, link, page, locked, actor, counts, now, immediate):
    pn_std = item["pnStd"]
    upstream_at = _parse_upstream_time(item.get("updatedAt")) or now
    normalized = normalize_pn(pn_std)
    pn, source = None, None
    if link is not None and link.pn_id is not None:
        pn = _locked_pn(session, locked, link.pn_id)
        if pn is not None:
            source = "link"
    if pn is None:
        pn = _snapshot_locked(locked, part_id, page.snapshot)
        if pn is not None:
            source = "snapshot"
    if pn is None:
        for pn_id in sorted(page.norms.get(normalized, [])):
            pn = _locked_pn(session, locked, pn_id)
            if pn is not None:
                source = "norm"
                break
    if pn is None:
        # V 码候选按页批量预判；与页内号码互为 V 码基的仍逐行实查。
        vcode_hit = (
            _vcode_conflict_exists(session, normalized)
            if normalized in page.risky_norms
            else normalized in page.vcode_conflicts
        )
        if vcode_hit:
            _record_conflict(
                session, part_id, "vcode_candidate", {"pn_std": pn_std[:256]}, now, counts
            )
            _link_upsert(
                session,
                page,
                part_id,
                pn_std,
                upstream_at,
                now,
                pn_id=None,
                status="active",
                link=link,
            )
            counts["skipped"] += 1
            return
        pn, outcome = provision_catalog_pn(session, pn_std, actor.id, revive=False, refresh=False)
        if outcome in {"exists_active", "exists_merged", "exists_inactive"}:
            # 与人工建号竞争的极端时序：号码已存在，按既有商品处理。
            source = "race"
        else:
            source = "provision"
            page.shell_ids.add(pn.id)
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
        link = _link_upsert(
            session,
            page,
            part_id,
            pn_std,
            upstream_at,
            now,
            pn_id=None,
            status="active",
            link=link,
        )
        link.pn_id = None
        counts["skipped"] += 1
        return
    if source not in {"link", "provision"}:
        binding = _pn_binding(session, pn.id, part_id, page.bindings)
        if binding is not None:
            _record_conflict(
                session,
                part_id,
                "identity_occupied",
                {"pn_id": str(pn.id), "occupied_part_id": binding.part_id},
                now,
                counts,
            )
            _link_upsert(
                session,
                page,
                part_id,
                pn_std,
                upstream_at,
                now,
                pn_id=None,
                status="active",
                link=link,
            )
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
                page.shell_ids.add(pn.id)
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
        if _is_pure_shell(session, pn, actor.id):
            # 墓碑下架的纯目录壳随上游恢复 active 而撤销下架，可逆承诺在此兑现。
            pn.catalog_active = True
            page.shell_ids.add(pn.id)
        else:
            # 人工停用的既有商品（如仅下单辅助编号档案）不复活：保持停用、
            # 仍绑定映射并更新快照，写冲突交人工决定是否重新上架。
            _record_conflict(
                session,
                part_id,
                "inactive_existing",
                {"pn_id": str(pn.id), "pn_norm": pn.pn_norm[:256]},
                now,
                counts,
            )
            clean = False
    pn.itsp_snapshot = _build_snapshot(item, pn, part_id, now)
    if source == "provision":
        # 刚建号的零库存壳不可能有已应用台账行，跳过台账三表 join。
        refresh_catalog(session, pn, include_excel=False)
    else:
        refresh_catalog(session, pn)
    was_merged = link is not None and link.status == "merged"
    _link_upsert(
        session,
        page,
        part_id,
        pn_std,
        upstream_at,
        now,
        pn_id=pn.id,
        status="active",
        link=link,
    )
    if link is None:
        counts["created" if source == "provision" else "bound"] += 1
    elif was_merged or source == "link":
        counts["updated"] += 1
    else:
        counts["bound"] += 1
    if immediate:
        if clean:
            _resolve_conflicts(session, part_id, now)
    else:
        page.clean[part_id] = clean


def _apply_merged(session, item, part_id, link, page, locked, actor, counts, now, immediate):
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
    target = None
    if merged_into == part_id:
        _record_conflict(session, part_id, "tombstone_not_root", {"reason": "self"}, now, counts)
        clean = False
    elif merged_into is not None:
        # 目标映射看 page.links：含页预取的既有墓碑目标，也含本页更早行刚
        # 登记的新建墓碑（_link_upsert 回写）；页事务独占导入锁，无并发写映射。
        target = page.links.get(merged_into)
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
        pn = _snapshot_locked(locked, part_id, page.snapshot)
        if pn is not None:
            source = "snapshot"
    if pn is None:
        normalized = normalize_pn(pn_std)
        for pn_id in sorted(page.norms.get(normalized, [])):
            pn = _locked_pn(session, locked, pn_id)
            if pn is not None:
                source = "norm"
                break
    if pn is not None and source != "link":
        binding = _pn_binding(session, pn.id, part_id, page.bindings)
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
        consistent = (
            target is not None
            and target.status == "active"
            and target.pn_id is not None
            and pn.merged_into_id == target.pn_id
        )
        if consistent:
            # shop 写穿/跟随合并已经完成：源 PA 已并入 B 当前绑定的商品。
            # 只清结这两类冲突；其他未清结冲突仍保持 open，交人工处理。
            resolve_merge_conflicts(session, part_id, now)
            clean = False
        elif _is_pure_shell(session, pn, actor.id):
            # 墓碑对纯目录壳可逆下架；有业务引用的商品保持上架转人工。
            if pn.catalog_active:
                pn.catalog_active = False
                page.shell_ids.add(pn.id)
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
        page,
        part_id,
        pn_std,
        upstream_at,
        now,
        pn_id=pn.id if pn is not None else None,
        status="merged",
        merged_into=merged_into,
        link=link,
    )
    if immediate:
        if clean:
            _resolve_conflicts(session, part_id, now)
    else:
        page.clean[part_id] = clean


def _older_than_mirror(part_id, link, upstream_at, page, locked) -> bool:
    """网络读发生在锁外；锁内拒绝旧页/旧通知覆盖已镜像的新版本。

    /changes 可独立更新 PN 快照，故同时检查已锁 PN 的版本。缺少源时间的
    行不能覆盖已知版本；新建行的旧兼容行为由既有应用逻辑负责。
    """
    pn_ids = set(page.snapshot.get(part_id, []))
    if link is not None and link.pn_id is not None:
        pn_ids.add(link.pn_id)
    return older_than_mirror(
        part_id,
        upstream_at,
        link=link,
        snapshots=(locked[pn_id].itsp_snapshot for pn_id in pn_ids if pn_id in locked),
    )


def _apply_item(session, item, actor, counts, now, page, locked, immediate):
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
    # 有效 part 的映射：页预取 + 本页更早行登记（_link_upsert 回写 page.links）。
    # None 即确证不存在（导入顾问锁下无并发映射写；重复 partId 第二行会看到首行）。
    link = page.links.get(part_id)
    upstream_at = _parse_upstream_time(item.get("updatedAt"))
    merged_into = item.get("mergedIntoId")
    if _older_than_mirror(part_id, link, upstream_at, page, locked):
        page.unchanged.append(part_id)
        counts["unchanged"] += 1
        return
    if (
        link is not None
        and upstream_at is not None
        and link.upstream_updated_at == upstream_at
        and link.pn_std == item["pnStd"]
        and link.status == status
        and link.merged_into_part_id
        == (merged_into if status == "merged" and type(merged_into) is int else None)
        and status == "active"
        and link.pn_id is not None
        and part_id not in page.open_conflicts
    ):
        # 全量对账重放未变化行：映射与水位一致即只刷 last_seen_at（页尾批量），
        # 不改 PN、不重写快照、不 refresh_catalog，因此不产生 dirty 也不推 catalog_revision。
        # 墓碑行不享受跳过：目标 part 是否已成墓碑是跨行状态，增量重放时仍需
        # 逐行复核 tombstone_not_root；墓碑占比极小，不构成性能负担。
        # 带未清结冲突的行不享受跳过：跳过不刷新冲突时间也不复核清结条件。
        pn = locked.get(link.pn_id)
        if pn is None or pn.merged_into_id is None:
            page.unchanged.append(part_id)
            counts["unchanged"] += 1
            return
        # 绑定 PN 已被人工合并：不按未变化跳过，走完整路径让冲突持续可见。
    if status == "merged":
        _apply_merged(session, item, part_id, link, page, locked, actor, counts, now, immediate)
    else:
        _apply_active(session, item, part_id, link, page, locked, actor, counts, now, immediate)


def _plan_bulk_page(items, page, locked, duplicate_parts):
    """页级快路径规划：整页都是未变化行、纯建号行或纯映射墓碑时返回计划。

    任何一行命中其余分支（既有映射更新、快照/号码命中、V 码候选、页内
    V 码基或重复号码、重复 partId、带未清结冲突的行、无效行、同页墓碑链、
    绑定 PN 已被人工合并）都返回 None，整页退回逐行应用——两条路径产物
    逐字段等价。
    """
    if duplicate_parts or page.risky_norms:
        return None
    page_status = {
        entry.get("partId"): entry.get("status")
        for entry in items
        if type(entry.get("partId")) is int
    }
    seen_norms = set()
    unchanged, creates, tombstones = [], [], []
    for entry in sorted(
        items, key=lambda value: value.get("partId") if type(value.get("partId")) is int else 0
    ):
        part_id = entry.get("partId")
        pn_std = entry.get("pnStd")
        status = entry.get("status")
        normalized = normalize_pn(pn_std) if isinstance(pn_std, str) else ""
        if (
            type(part_id) is not int
            or part_id < 1
            or not normalized
            or len(normalized) > 256
            or status not in {"active", "merged"}
        ):
            return None  # 无效行：逐行留档 invalid_item
        if normalized in seen_norms:
            return None  # 页内重复号码：逐行按号码竞争路径处置
        seen_norms.add(normalized)
        link = page.links.get(part_id)
        upstream_at = _parse_upstream_time(entry.get("updatedAt"))
        merged_into = entry.get("mergedIntoId")
        if _older_than_mirror(part_id, link, upstream_at, page, locked):
            unchanged.append(part_id)
            continue
        if (
            link is not None
            and upstream_at is not None
            and link.upstream_updated_at == upstream_at
            and link.pn_std == pn_std.strip()
            and link.status == status
            and link.merged_into_part_id
            == (merged_into if status == "merged" and type(merged_into) is int else None)
            and status == "active"
            and link.pn_id is not None
            and part_id not in page.open_conflicts
        ):
            # 未变化跳过条件与 _apply_item 同口径；绑定 PN 被人工合并走逐行。
            pn = locked.get(link.pn_id)
            if pn is None or pn.merged_into_id is None:
                unchanged.append(part_id)
                continue
            return None
        if link is not None or part_id in page.snapshot or normalized in page.norms:
            return None  # 既有映射 / 快照身份 / 号码命中：逐行处置
        if status == "active":
            if normalized in page.vcode_conflicts:
                return None  # V 码候选：逐行留档 vcode_candidate
            creates.append((part_id, {**entry, "pnStd": pn_std.strip()}, upstream_at))
            continue
        if type(merged_into) is not int or merged_into < 1 or merged_into == part_id:
            return None
        target = page.links.get(merged_into)
        if target is not None and target.status == "merged":
            return None  # 指向既有墓碑：逐行留档 tombstone_not_root
        if (
            merged_into in page_status
            and page_status[merged_into] == "merged"
            and merged_into < part_id
        ):
            return None  # 同页更早墓碑：逐行在应用时即可发现一跳断裂
        tombstones.append((part_id, {**entry, "pnStd": pn_std.strip()}, upstream_at))
    return unchanged, creates, tombstones


def _apply_bulk_page(session, plan, page, actor, counts, now):
    """批量应用：离体 ORM 实例做纯内存投影，取列组后整页 Core 批量落库。

    与逐行路径共用 _build_snapshot 与 _project_catalog 的取值逻辑，产物
    等价（test_bulk_page_and_per_row_fallback... 逐字段核对）。单元工作
    flush 每页约 360ms，Core executemany 约 180ms；且不再需要为裸 UUID
    外键手工排序——pn、sku、link 三次批量 INSERT 的先后即依赖序。未显式
    赋值的列由 Core 在执行时取与 ORM flush 相同的 Python 端列默认值。
    """
    unchanged, creates, tombstones = plan
    for part_id in unchanged:
        page.unchanged.append(part_id)
        counts["unchanged"] += 1
    pn_columns = set(PN.__table__.c.keys())
    pn_rows, sku_rows, link_rows = [], [], []
    for part_id, item, upstream_at in creates:
        pn = PN(
            # id 显式生成：default=uuid4 在 flush 时才求值，而映射和壳清理
            # 读的是这里的显式值；快照建号与逐行 provision 建号同口径。
            id=uuid4(),
            pn_display=item["pnStd"],
            pn_norm=normalize_pn(item["pnStd"]),
            created_by=actor.id,
        )
        # 瞬态实例的列默认值要到 flush 才生效；逐行路径先经 provision flush，
        # _project_catalog 的 before 快照读到 ''/{}，这里不补齐就读到 None，
        # 同一行两路建号的 catalog_revision 会相差 1。补齐成 flush 后同态。
        pn.brand = pn.manufacturer = pn.category_major = pn.category_minor = pn.summary = ""
        pn.specs = {}
        pn.source_conflicts = {}
        pn.itsp_snapshot = _build_snapshot(item, pn, part_id, now)
        _project_catalog(pn, [])  # 零库存壳无台账行，与 include_excel=False 同口径
        pn_rows.append({key: value for key, value in pn.__dict__.items() if key in pn_columns})
        for grade in ("good", "bad"):
            sku_rows.append({"id": uuid4(), "pn_id": pn.id, "grade": grade})
        page.shell_ids.add(pn.id)
        page.clean[part_id] = True
        counts["created"] += 1
        link_rows.append(
            {
                "source_namespace": NAMESPACE,
                "part_id": part_id,
                "pn_std": item["pnStd"][:256],
                "status": "active",
                "pn_id": pn.id,
                "merged_into_part_id": None,
                "upstream_updated_at": upstream_at or now,
                "last_seen_at": now,
            }
        )
    for part_id, item, upstream_at in tombstones:
        link_rows.append(
            {
                "source_namespace": NAMESPACE,
                "part_id": part_id,
                "pn_std": item["pnStd"][:256],
                "status": "merged",
                "pn_id": None,
                "merged_into_part_id": item["mergedIntoId"],
                "upstream_updated_at": upstream_at or now,
                "last_seen_at": now,
            }
        )
        page.clean[part_id] = True
        counts["tombstone"] += 1
    if pn_rows:
        session.execute(insert(PN), pn_rows)
        session.execute(insert(SKU), sku_rows)
    if link_rows:
        session.execute(insert(CatalogPartLink), link_rows)


def apply_catalog_items(session, items, now) -> Counter:
    """在共享镜像锁内应用目标项，不读写任何批量水位。"""
    _advisory_lock(session)
    counts = Counter()
    actor = _ensure_actor(session)
    links, snapshot, norms, bindings, open_conflicts = _prefetch_page(session, items)
    vcode_conflicts, risky_norms = _page_vcode_context(session, items)
    page = _PageContext(
        links, snapshot, norms, bindings, vcode_conflicts, risky_norms, open_conflicts
    )
    locked = _prelock_page_pns(session, links, snapshot, norms)
    # keyset 分页按 partId 唯一；防御性兜底：重复 partId 的行沿用逐行清结，
    # 与旧逐行 _resolve_conflicts 的行序语义一致。
    part_counts = Counter(
        entry.get("partId") for entry in items if type(entry.get("partId")) is int
    )
    duplicate_parts = {part for part, count in part_counts.items() if count > 1}
    plan = _plan_bulk_page(items, page, locked, duplicate_parts)
    if plan is not None:
        _apply_bulk_page(session, plan, page, actor, counts, now)
    else:
        for item in sorted(
            items,
            key=lambda entry: entry.get("partId") if type(entry.get("partId")) is int else 0,
        ):
            part_id = item.get("partId")
            _apply_item(
                session,
                item,
                actor,
                counts,
                now,
                page,
                locked,
                type(part_id) is int and part_id in duplicate_parts,
            )
    if page.unchanged:
        # 未变化行只批量刷新 last_seen_at，一条 UPDATE 覆盖整页。
        session.execute(
            update(CatalogPartLink)
            .where(
                CatalogPartLink.source_namespace == NAMESPACE,
                CatalogPartLink.part_id.in_(page.unchanged),
            )
            .values(last_seen_at=now)
        )
    clean_parts = [part for part, ok in page.clean.items() if ok]
    if clean_parts:
        # 页尾批量清结：等价逐行 _resolve_conflicts，一条 UPDATE 覆盖整页。
        session.execute(
            update(CatalogImportConflict)
            .where(
                CatalogImportConflict.source_namespace == NAMESPACE,
                CatalogImportConflict.part_id.in_(clean_parts),
                CatalogImportConflict.status == "open",
            )
            .values(status="resolved", last_seen_at=now)
        )
    if page.shell_ids:
        # 纯目录壳不进 NocoDB 库存投影（桥接侧同口径门槛）：建号/改名/上下架
        # 触发的 ('pn', 壳) dirty 事件在本页事务内删除，不积压投影队列。
        session.execute(
            delete(NocoProjectionDirty).where(
                NocoProjectionDirty.kind == "pn",
                NocoProjectionDirty.entity_id.in_(page.shell_ids),
            )
        )
    return counts


def _apply_page(
    sessions, envelope, cursor_sent, run_id, mode, generation=None, deadline=None,
) -> tuple[Counter, bool]:
    """单页一个事务：顾问锁内复核水位，幂等应用并推进游标。"""
    items = envelope["items"]
    has_more = envelope["hasMore"]
    next_cursor = envelope["nextCursor"]
    counts = Counter()
    now = now_utc()
    with sessions.begin() as session, _page_budget(session, deadline):
        _advisory_lock(session)
        state = session.scalar(
            select(CatalogImportState)
            .where(CatalogImportState.source_namespace == NAMESPACE)
            .with_for_update()
        )
        if mode == "full" and generation is not None and (
            state is None or state.full_generation != generation
            or not _full_pass_in_progress(state)
        ):
            raise _SupersededPass()
        cursor_field = "cursor" if mode == "full" else "incremental_cursor"
        if state is None or getattr(state, cursor_field) != cursor_sent:
            raise _StaleCursor()
        if items and next_cursor == cursor_sent:
            # 契约 §2：keyset 非空页末行游标必大于请求游标；相等即上游
            # 重放/异常，继续消费只会无限重复同一页，整轮失败不推进水位。
            raise PageContractError("非空页 nextCursor 未前进，疑似上游重放")
        counts = apply_catalog_items(session, items, now)
        if items:
            # 契约：非空页 nextCursor 恒非空；空页保留原水位。
            setattr(state, cursor_field, next_cursor)
            state.updated_at = now
        if not has_more and mode == "full":
            _reconcile_tombstone_targets(session, now, counts)
            state.last_full_pass_completed_at = now
            state.updated_at = now
            # 首次独立全扫可建立增量起点；已有增量进度绝不被全扫重置。
            if state.incremental_cursor is None and items:
                state.incremental_cursor = next_cursor
        run = session.get(CatalogImportRun, run_id)
        run.pages += 1
        for key in (
            "created",
            "bound",
            "updated",
            "unchanged",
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


def _read_cursor(sessions, mode="full", deadline=None) -> str | None:
    with sessions() as session, _page_budget(session, deadline):
        state = session.scalar(
            select(CatalogImportState).where(CatalogImportState.source_namespace == NAMESPACE)
        )
        field = "cursor" if mode == "full" else "incremental_cursor"
        return getattr(state, field) if state is not None else None


def _dry_run_cursor(sessions, mode):
    with sessions() as session:
        state = session.get(CatalogImportState, NAMESPACE)
        if state is None:
            return None
        if mode == "incremental":
            return state.incremental_cursor
        return state.cursor if _full_pass_in_progress(state) else None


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


def _begin_pass(sessions, settings, requested="auto", deadline=None) -> tuple[str, int]:
    """全扫只重置旧协议 cursor；增量水位不受定期对账影响。"""
    now = now_utc()
    with sessions.begin() as session, _page_budget(session, deadline):
        _advisory_lock(session)
        state = session.scalar(
            select(CatalogImportState)
            .where(CatalogImportState.source_namespace == NAMESPACE)
            .with_for_update()
        )
        if state is None:
            state = CatalogImportState(
                source_namespace=NAMESPACE, cursor=None, incremental_cursor=None,
                updated_at=now, full_generation=0,
            )
            session.add(state)
        mode = requested
        if mode == "auto":
            mode = "full" if _full_pass_due(state, settings, now) else "incremental"
        if mode == "full" and not _full_pass_in_progress(state):
            state.cursor = None
            state.full_pass_started_at = now
            state.full_generation += 1
            state.updated_at = now
        return mode, state.full_generation


def run_import(
    sessions, settings: Settings, *, provider=None, max_pages=None, dry_run=False,
    mode="auto", max_seconds=None,
) -> dict:
    """按水位拉取并应用 /list 页；失败整轮标记 failed，不吞契约错误。"""
    started = time.monotonic()
    if mode not in {"auto", "full", "incremental"}:
        raise ValueError("目录同步模式必须是 auto、full 或 incremental")
    deadline = started + max_seconds if max_seconds is not None else None
    if provider is None and (
        not settings.itsp_catalog_url or not settings.itsp_catalog_token.get_secret_value()
    ):
        return {"status": "unconfigured", "pages": 0}
    provider = provider or ItspCatalog(
        str(settings.itsp_catalog_url),
        settings.itsp_catalog_token.get_secret_value(),
        list_max_bytes=settings.catalog_import_max_bytes,
    )
    if dry_run:
        mode = _current_mode(sessions, settings) if mode == "auto" else mode
        generation = None
    else:
        mode, generation = _begin_pass(sessions, settings, mode, deadline)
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
        dry_cursor = _dry_run_cursor(sessions, mode) if dry_run else None
        while max_pages is None or pages < max_pages:
            if deadline is not None and time.monotonic() >= deadline:
                break
            if pages >= SAFE_PAGE_LIMIT:
                raise PageContractError("页数超出安全上限，疑似上游分页异常")
            cursor = dry_cursor if dry_run else _read_cursor(sessions, mode, deadline)
            if deadline is not None and isinstance(provider, ItspCatalog):
                envelope = provider.list_parts(
                    cursor, settings.catalog_import_page_size,
                    timeout_seconds=max(0.001, deadline - time.monotonic()),
                )
            else:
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
                applied, pass_ended = _apply_page(
                    sessions, envelope, cursor, run_id, mode, generation, deadline,
                )
            except _SupersededPass:
                break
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
                "unchanged",
                "tombstone",
                "deactivated",
                "conflict",
                "skipped",
            ):
                setattr(run, f"{key}_count", counts.get(key, 0))
            run.error = error
            run.finished_at = now_utc()
    status = "failed" if error else ("completed" if pages else "current")
    counters = (
        "created",
        "bound",
        "updated",
        "unchanged",
        "tombstone",
        "deactivated",
        "conflict",
        "skipped",
    )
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


def run_scheduled_import(sessions, settings, *, provider=None) -> dict:
    """每次 tick 先推进增量，再为到期/未完成全扫分配独立页数和时间预算。"""
    def lane(mode, pages):
        try:
            return run_import(
                sessions, settings, provider=provider, mode=mode, max_pages=pages,
                max_seconds=settings.catalog_import_lane_seconds,
            )
        except Exception as failure:
            # 开始/读取水位也可能争锁失败；一条通道失败不能吃掉另一条预算。
            logger.warning("目录调度通道=%s 暂缓，异常类别=%s", mode, type(failure).__name__)
            return {"status": "failed", "mode": mode, "pages": 0,
                    "error": type(failure).__name__}

    incremental = lane("incremental", settings.catalog_import_incremental_pages_per_tick)
    full = None
    if _current_mode(sessions, settings) == "full":
        full = lane("full", settings.catalog_import_pages_per_tick)
    return {"incremental": incremental, "full": full}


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
    parser.add_argument("--mode", choices=("auto", "incremental", "full"), default="auto",
                        help="auto 兼容旧行为；incremental 只追增量；full 开始或续跑完整对账")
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
                    mode=args.mode,
                )
            )
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
