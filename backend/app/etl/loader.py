"""幂等入库：维度 upsert（字段优先级）+ 事实去重 upsert + 库存求和（§6.4/§7.5）。

调用方（pipeline）负责事务边界与 batch。本模块所有写操作复用传入 session。

主数据重定向（整改 P3）——导入时商品身份解析按三层确定，防止治理成果被导入冲掉：
1. 别名重定向：pn_raw 命中 status='active' 且指向其它型号的 part_alias
   （人工审核接受的别名/合并产生的映射）→ 直接用别名的 part_id，不再重复建档；
2. 合并重定向：pn_std 命中 status='merged' 的墓碑行 → 沿 merged_into_id 链取目标
   （合并服务做路径压缩，链长通常 ≤1，循环上限防御坏数据）；
3. 其余 → 照常按 pn_std upsert 建档。
明细行 pn_std/pn_raw 一律保留 cleaner 归一原文（不改写为目标 pn）——这是
追溯与合并回滚归属判定的前提；商品身份只体现在 part_id。
"""
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import and_, case, delete, func, or_, select, true, tuple_, update, values
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.etl import expense_void, mapping
from app.etl.order_amount_snapshot import write_order_amount_snapshot
from app.etl.sales_receivable import write_sales_receivable
from app.etl.transform import SOFT_ERROR_TYPES, ErrorRec, TransformResult
from app.models.dimensions import DimCustomer, DimPart, DimSupplier, PartAlias
from app.models.inventory import Inventory
from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    FProjectExpense,
    MaintenanceContractWorkbookState,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceProjectWorkbookState,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.models.purchase import FPurchaseLine, FPurchaseOrder
from app.models.sales import (
    FSalesLine,
    FSalesOrder,
    FSalesReconciliationSnapshot,
)
from app.models.system import SysAuditLog
from app.services import catalog_delivery, maintenance_cost_invalidation
from app.services import maintenance_project_operations as _project_ops
from app.services.sales_reconciliation import (
    SOURCE_IMPORT,
    snapshot_rows_from_orders,
)

_log = logging.getLogger("loader")
_CHUNK = 1000  # 每批行数，控制单语句参数数 < PostgreSQL 65535 上限
_MERGE_CHAIN_LIMIT = 10
# 覆盖留痕（🥉/§3）：upsert/库存覆盖既有行时写 before/after，超量只记汇总防审计爆量。
_AUDIT_OVERWRITE_MAX = 2000
_AUDIT_IGNORE = {"import_batch_id"}   # 变化检测忽略（每次导入必变，非业务冲突）
# 采购/销售行的导入自有 flag（anomaly.line_flags 决策树根只产出这两个）；
# profit.recompute 会追加派生 flag（no_cost/neg_margin/excluded_*），重导时
# 被覆盖回导入子集——该 flap 不算语义变化（changed_keys 判定的 compare_subset）。
_ORDER_LINE_IMPORT_FLAGS = frozenset({"zero_price", "amount_mismatch"})


def _jsonable(v):
    """JSONB 安全化：Decimal→str、date/datetime→isoformat，其余原样（list[str]/int/None 均可）。"""
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def _audit_overwrites(session: Session, entity_type: str, table: str,
                      entries: list[tuple], operated_by: str | None, batch_id: int) -> None:
    """对被覆盖的行写 SysAuditLog（before/after）。entries: [(entity_id, before_dict, after_dict)]。"""
    if not entries:
        return
    reason = f"导入覆盖（batch {batch_id} · {table}）"
    if len(entries) > _AUDIT_OVERWRITE_MAX:
        session.add(SysAuditLog(
            entity_type=entity_type, entity_id=batch_id, action="overwrite",
            before_json=None,
            after_json={"overwritten_rows": len(entries),
                        "note": f"超过 {_AUDIT_OVERWRITE_MAX} 行，仅记总数"},
            reason=reason, operated_by=operated_by))
        return
    for eid, before, after in entries:
        session.add(SysAuditLog(
            entity_type=entity_type, entity_id=eid, action="overwrite",
            before_json=before, after_json=after, reason=reason, operated_by=operated_by))


class MergeChainError(Exception):
    """merged_into_id 链超限/成环（数据损坏），拒绝整批导入。"""


class ImportConcurrencyConflict(RuntimeError):
    """A concurrent ownership change invalidated the import lock envelope."""


class ImportIntegrityError(ValueError):
    """Imported facts cannot be projected without guessing or stale data."""


class WorkbookInvalidationConflictError(ImportConcurrencyConflict):
    """写后复核发现归属项目超出 upsert 前的预锁集合——fail closed，整批回滚。"""


@dataclass
class MaintenanceImportLockEnvelope:
    """WBDD 导入前预锁的自动归属目标；load 后只允许复用，不得补锁。"""

    target_project_ids: set[str]
    states: dict[str, MaintenanceProjectWorkbookState] = field(default_factory=dict)
    projects: dict[str, MaintenanceProject] = field(default_factory=dict)


def _probe_assigned_project_ids(session: Session,
                                source_order_ids) -> set[str]:
    """当前生效挂靠 probe（只读不加锁）：source_order_id → 稳定项目 ID 集合。"""
    ids = sorted({str(s) for s in source_order_ids if s})
    if not ids:
        return set()
    out: set[str] = set()
    for chunk in _chunks(ids):
        out.update(session.scalars(
            select(MaintenanceSourceOrderAssignment.project_id).where(
                MaintenanceSourceOrderAssignment.source_order_id.in_(chunk),
                MaintenanceSourceOrderAssignment.is_active.is_(True),
            )
        ))
    return out


def _prelock_workbook_states(session: Session, source_order_ids) -> dict:
    """事实写入前：按解析到的 source order IDs probe 归属项目并排序预锁 state。

    全局锁序要求（K3 writer-side workbook revision invalidation）：workbook state
    必须先于任何 order/line 事实行锁获取；禁止在事实行锁之后再拿新 state 锁。
    """
    return _project_ops.lock_workbook_states(
        session,
        project_ids=_probe_assigned_project_ids(session, source_order_ids),
    )


def _bump_workbooks_for_changed_orders(
    session: Session,
    *,
    prelocked: dict,
    source_order_ids,
    changed_source_order_ids,
) -> list[str]:
    """写后复核 + 精确失效：语义变化的归属项目在同事务各 bump 一次。

    复核只读比对：若当前挂靠里出现预锁集合外的项目（导入期间被并发挂靠），
    此处绝不能新拿 state 锁（order/line 行锁已持有，反序即死锁面）——直接
    回滚整批 fail closed，调用方重试即可收敛。无业务字段变化（仅
    import_batch_id/时间戳刷新）的项目不 bump。
    """
    unexpected = _probe_assigned_project_ids(session, source_order_ids) - set(prelocked)
    if unexpected:
        raise WorkbookInvalidationConflictError(
            "导入期间出现预锁集合外的项目挂靠（并发变更），请重试："
            f"{sorted(unexpected)}"
        )
    bumped: list[str] = []
    for pid in sorted(_probe_assigned_project_ids(session, changed_source_order_ids)):
        state = prelocked.get(pid)
        if state is None:
            continue  # 不可能分支：changed ⊆ probe 范围，且上面已 fail closed
        _project_ops.bump_locked_workbook_revision(session, state=state)
        bumped.append(pid)
    return bumped


def _chunks(seq: list, n: int = _CHUNK):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _alias_redirects(session: Session, rows: list[dict]) -> dict[str, int]:
    """pn_raw → part_id：已生效且指向「与本行归一结果不同型号」的别名。

    恒等别名（alias.pn_std == 行 pn_std）不构成重定向，照常走建档/enrich 路径。
    """
    raw_to_std = {r["pn_raw"]: r["pn_std"] for r in rows if r.get("pn_raw")}
    if not raw_to_std:
        return {}
    out: dict[str, int] = {}
    for chunk in _chunks(list(raw_to_std.keys())):
        for pn_raw, a_std, a_part in session.execute(
            select(PartAlias.pn_raw, PartAlias.pn_std, PartAlias.part_id).where(
                PartAlias.pn_raw.in_(chunk),
                PartAlias.status == "active",
                PartAlias.part_id.is_not(None),
            )
        ).all():
            if a_std != raw_to_std[pn_raw]:
                out[pn_raw] = a_part
    return out


def _resolve_merged(session: Session, ids: set[int]) -> dict[int, tuple[int, str]]:
    """id → (最终 part_id, 最终 pn_std)：沿 merged_into_id 链重定向到 active 行。"""
    out: dict[int, tuple[int, str]] = {}
    if not ids:
        return out
    info: dict[int, tuple[str, int | None, str]] = {}

    def _load(batch: set[int]) -> None:
        for chunk in _chunks(list(batch)):
            for pid, pn, status, into in session.execute(
                select(DimPart.id, DimPart.pn_std, DimPart.status, DimPart.merged_into_id)
                .where(DimPart.id.in_(chunk))
            ).all():
                info[pid] = (status, into, pn)

    _load(ids)
    for start in ids:
        cur = start
        for _ in range(_MERGE_CHAIN_LIMIT):
            status, into, pn = info[cur]
            if status != "merged" or into is None:
                out[start] = (cur, pn)
                break
            if into not in info:
                _load({into})
            cur = into
        else:
            raise MergeChainError(f"part {start} 的合并链超过 {_MERGE_CHAIN_LIMIT} 跳，疑似成环")
    return out


def _merge_part_attrs(rows: list[dict], is_sales: bool) -> dict[str, dict]:
    """同一 pn_std 聚合属性：描述/品牌/单位取首个非空，needs_review 取 OR，品类仅销售。"""
    out: dict[str, dict] = {}
    for r in rows:
        pn = r["pn_std"]
        a = out.setdefault(pn, {
            "pn_std": pn, "pn_raw_sample": r.get("pn_raw"),
            "description": None, "brand": None, "machine_or_part": None, "unit": None,
            "category_major": None, "category_minor": None, "needs_review": False,
        })
        for f in ("description", "brand", "machine_or_part", "unit"):
            if a[f] is None and r.get(f) is not None:
                a[f] = r[f]
        if is_sales:
            for f in ("category_major", "category_minor"):
                if a[f] is None and r.get(f) is not None:
                    a[f] = r[f]
        a["needs_review"] = a["needs_review"] or bool(r.get("needs_review"))
    return out


def _upsert_parts(session: Session, part_attrs: dict[str, dict], is_sales: bool) -> dict[str, int]:
    """upsert dim_part；返回 pn_std -> id（未做合并重定向的原始 id）。

    字段优先级（§7.5）：描述/品牌/单位 fill-if-empty；品类仅销售可写（COALESCE 新值优先）；
    needs_review 取 OR。占位品类已在 cleaner 置空，故采购/库存天然不写品类。
    merged 墓碑行不做属性 enrich（属性应落到合并目标上，由调用方重定向后处理）。
    """
    if not part_attrs:
        return {}

    out: dict[str, int] = {}
    for chunk in _chunks(list(part_attrs.values())):
        # RETURNING 只含本事务实际插入的身份；并发建档由 pn_std 唯一约束裁定。
        inserted = dict(session.execute(
            pg_insert(DimPart).values(chunk)
            .on_conflict_do_nothing(index_elements=[DimPart.pn_std])
            .returning(DimPart.pn_std, DimPart.id)
        ).all())
        out.update(inserted)
        if inserted:
            catalog_delivery.enqueue_many(session, inserted.values())

        existing = [row for row in chunk if row["pn_std"] not in inserted]
        if existing:
            out.update(_enrich_existing_parts(session, existing, is_sales))
    return out


def _enrich_existing_parts(session: Session, rows: list[dict], is_sales: bool) -> dict[str, int]:
    """更新已有型号，返回原身份给调用方处理合并重定向。"""
    fields = tuple(rows[0])
    incoming = values(*(DimPart.__table__.c[f] for f in fields), name="incoming").data([
        tuple(row[f] for f in fields) for row in rows
    ])

    def _respect_lock(field: str, normal):
        """采购人工维护过(locked_fields 含该字段)→ 一律保留人工值；否则走原优先级。
        "和氚云无 API、把服务器 PN 做成自治主数据"的地基：重导永不覆盖采购改过的字段。"""
        return case((DimPart.locked_fields.contains([field]), getattr(DimPart, field)),
                    else_=normal)

    # fill-if-empty：保留已有值，空则用新值（locked 字段则完全保留人工值）
    set_ = {
        "description": _respect_lock(
            "description", func.coalesce(DimPart.description, incoming.c.description)),
        "brand": _respect_lock(
            "brand", func.coalesce(DimPart.brand, incoming.c.brand)),
        "machine_or_part": _respect_lock(
            "machine_or_part",
            func.coalesce(DimPart.machine_or_part, incoming.c.machine_or_part)),
        "unit": _respect_lock("unit", func.coalesce(DimPart.unit, incoming.c.unit)),
        "pn_raw_sample": func.coalesce(DimPart.pn_raw_sample, incoming.c.pn_raw_sample),
        "needs_review": or_(DimPart.needs_review, incoming.c.needs_review),
    }
    if is_sales:
        # 销售可改写品类：新值非空优先（但采购锁定的品类不被覆盖）
        set_["category_major"] = _respect_lock(
            "category_major",
            func.coalesce(incoming.c.category_major, DimPart.category_major))
        set_["category_minor"] = _respect_lock(
            "category_minor",
            func.coalesce(incoming.c.category_minor, DimPart.category_minor))
    # 显式按业务变化推进 updated_at（D-36 v1 /list 游标）；
    # 只在业务列真有变化时推进，重导同一文件不制造“伪变更”。墓碑冲突被下方 WHERE 跳过。
    business = sorted(set_)
    set_["updated_at"] = case(
        (tuple_(*(set_[k] for k in business)).is_distinct_from(
            tuple_(*(getattr(DimPart, k) for k in business))), func.now()),
        else_=DimPart.updated_at,
    )
    updated = dict(session.execute(update(DimPart.__table__).where(
        DimPart.pn_std == incoming.c.pn_std, DimPart.status != "merged"
    ).values(set_).returning(DimPart.pn_std, DimPart.id)).all())

    skipped = [row["pn_std"] for row in rows if row["pn_std"] not in updated]
    if skipped:
        # 墓碑保留原 id。若发生并发改名，回滚后须从别名解析重新开始。
        tombstones = dict(session.execute(select(DimPart.pn_std, DimPart.id).where(
            DimPart.pn_std.in_(skipped), DimPart.status == "merged"
        ).with_for_update(key_share=True)).all())
        if len(tombstones) != len(skipped):
            raise ImportConcurrencyConflict("导入期间商品身份已变更，请重试")
        updated.update(tombstones)
    return updated


def _resolve_line_parts(session: Session, rows: list[dict],
                        is_sales: bool) -> tuple[dict[str, tuple[int, str]], int]:
    """对一批明细/库存行做完整商品身份解析。

    返回 (pn_raw → (最终 part_id, 该 part 的 pn_std), 参与建档的型号数)。
    别名重定向的行不参与 dim_part 建档/enrich（防复活已治理的重复建档）。
    """
    redirect = _alias_redirects(session, rows)
    create_rows = [r for r in rows if r.get("pn_raw") not in redirect]
    part_attrs = _merge_part_attrs(create_rows, is_sales)
    pn_to_id = _upsert_parts(session, part_attrs, is_sales)

    resolved = _resolve_merged(session, set(pn_to_id.values()) | set(redirect.values()))
    out: dict[str, tuple[int, str]] = {}
    for r in rows:
        raw = r.get("pn_raw")
        pid = redirect.get(raw) if raw in redirect else pn_to_id.get(r["pn_std"])
        if pid is not None:
            out[raw] = resolved[pid]
    return out, len(part_attrs)


def _upsert_aliases(session: Session, rows: list[dict],
                    resolution: dict[str, tuple[int, str]]) -> None:
    """别名落库：pn_raw → (归属 part_id, 该 part 的 pn_std)。

    status 与 needs_review 由同一处派生（待审=pending），防双真相源；
    已有别名行不改写（人工审核结果优先，on conflict do nothing）。
    """
    seen = {}
    for r in rows:
        raw = r.get("pn_raw")
        if not raw or raw not in resolution:
            continue
        pid, canonical_pn = resolution[raw]
        pending = bool(r.get("needs_review"))
        seen[raw] = {"pn_raw": raw, "pn_std": canonical_pn, "part_id": pid,
                     "source": "auto", "needs_review": pending,
                     "status": "pending" if pending else "active"}
    if not seen:
        return
    for chunk in _chunks(list(seen.values())):
        stmt = pg_insert(PartAlias).values(chunk)
        session.execute(stmt.on_conflict_do_nothing(index_elements=[PartAlias.pn_raw]))


def _upsert_named_dim(session: Session, model, rows: list[dict], extra_cols: list[str]) -> dict[str, int]:
    """供应商/客户按 name_raw upsert，缺失属性 fill-if-empty。返回 name_raw -> id。"""
    dedup = {}
    for r in rows:
        if r.get("name_raw"):
            dedup[r["name_raw"]] = r
    if not dedup:
        return {}
    for chunk in _chunks(list(dedup.values())):
        stmt = pg_insert(model).values(chunk)
        set_ = {c: func.coalesce(getattr(model, c), getattr(stmt.excluded, c)) for c in extra_cols}
        session.execute(stmt.on_conflict_do_update(index_elements=[model.name_raw], set_=set_))
    out: dict[str, int] = {}
    for chunk in _chunks(list(dedup.keys())):
        for n, i in session.execute(select(model.name_raw, model.id).where(model.name_raw.in_(chunk))).all():
            out[n] = i
    return out


def _upsert_maintenance_lines(session: Session, rows: list[dict], conflict_col,
                              update_cols: list[str] | None = None,
                              audit: tuple | None = None,
                              *, batch_id: int | None = None,
                              operated_by: str | None = None) -> dict:
    """f_maintenance_line 专用 upsert：与 _upsert_facts 的差异——

    1. D-34 字段保护：页面/工作簿共用的人工账本保护实际改过的字段，
       历史整行保护不转换；人工新建身份的所有列保留，不被原件挪单；
    2. 审计/changed_keys 用「override 屏蔽后的有效值」比对，不会记下
       从未发生的覆盖（审查 #4）；
    3. 仅 maintenance 链路使用；其他四条事实链路继续走通用 _upsert_facts。

    compare_subset（anomaly_flags 导入自有子集）语义原样保留。
    """
    from app.services import maintenance_field_protection as protection

    import_flags = maintenance_cost_invalidation.IMPORT_ANOMALY_FLAGS

    def _cmp_value(col: str, value):
        if col == "anomaly_flags":
            return sorted(v for v in (value or []) if v in import_flags)
        return value

    # 回执只增加聚合字段；旧 updated 仍表示同键既有行，不改保护或写入语义。
    # protected 计实际挡住了不同源值的行，可与 semantic_updated/unchanged 重叠。
    feedback = {"semantic_updated": 0, "unchanged": 0, "protected": 0,
                "protected_field_counts": {}, "legacy_review": 0}
    if update_cols is None:
        # skip 只尝试新增；没有比对既有值或评估人工保护，不能声称已评估为 0。
        feedback = {key: None for key in feedback}
    if not rows:
        return {"inserted": 0, "updated": 0, "skipped": 0, "changed_keys": set(),
                **feedback}
    # 事实计数按原始明细身份去重；source_rows_total 仍保留原件输入行数。
    unique_rows = len({row[conflict_col.name] for row in rows})
    if update_cols is None:
        # skip 写入沿用通用路径；回执按唯一明细身份计数。
        inserted = 0
        changed_keys: set = set()
        for chunk in _chunks(rows):
            stmt = pg_insert(FMaintenanceLine).values(chunk).on_conflict_do_nothing(
                index_elements=[conflict_col])
            got = session.execute(stmt.returning(conflict_col)).all()
            inserted += len(got)
            changed_keys.update(r[0] for r in got)
        return {"inserted": inserted, "updated": 0, "skipped": unique_rows - inserted,
                "changed_keys": changed_keys, **feedback}

    key_name = conflict_col.name
    keys = [r[key_name] for r in rows]
    # 既有行的 override 账本 + edited_source（一次查询带回）。新字段保护、
    # 历史整行保护和人工新建身份均由公共模块判定，SQL/回执/审计同源。
    before_by_key: dict = {}

    for chunk in _chunks(keys):
        sel_cols = [conflict_col, FMaintenanceLine.id,
                    FMaintenanceLine.manual_override,
                    FMaintenanceLine.edited_source,
                    *[getattr(FMaintenanceLine, c) for c in update_cols]]
        for row in session.execute(
            select(*sel_cols).where(conflict_col.in_(chunk))
        ).all():
            m = row._mapping
            before_by_key[m[key_name]] = (
                m["id"],
                {c: m[c] for c in update_cols},
                m["manual_override"] or {},
                m["edited_source"],
            )
    existing = len(before_by_key)

    for chunk in _chunks(rows):
        stmt = pg_insert(FMaintenanceLine).values(chunk)
        set_ = {}
        for c in update_cols:
            col = getattr(FMaintenanceLine, c)
            set_[c] = case(
                (protection.protection_condition(c, model=FMaintenanceLine), col),
                else_=stmt.excluded[c],
            )
        session.execute(stmt.on_conflict_do_update(
            index_elements=[conflict_col], set_=set_))

    # 原件的真实 PN 换绑与网页/工作簿同义：旧身份的人工价不得通过 line_id
    # 沿用到新身份。先读最终数据库身份，避免跨 chunk 重复行先换后还原时误退役；
    # 被保护挡住的 PN 不会产生有效身份变化。成本瀑布及历史账本内容保持。
    possible_rebindings = {
        before_by_key[r[key_name]][0]: before_by_key[r[key_name]][1]["part_id"]
        for r in rows
        if r[key_name] in before_by_key and "part_id" in update_cols
        and before_by_key[r[key_name]][1]["part_id"] != r.get("part_id")
    }
    rebindings: dict[int, tuple[int, int]] = {}
    for chunk in _chunks(sorted(possible_rebindings)):
        for line_id, part_id in session.execute(select(
            FMaintenanceLine.id, FMaintenanceLine.part_id,
        ).where(FMaintenanceLine.id.in_(chunk))):
            if possible_rebindings[line_id] != part_id:
                rebindings[line_id] = (possible_rebindings[line_id], part_id)
    for chunk in _chunks(sorted(rebindings)):
        # 全部需求明细已由上面的 upsert 持锁，此处只拿下游价账本锁。
        overrides = session.scalars(select(MaintenanceManualCostOverride).where(
            MaintenanceManualCostOverride.line_id.in_(chunk),
            MaintenanceManualCostOverride.active.is_(True),
        ).order_by(MaintenanceManualCostOverride.line_id).with_for_update()
          .execution_options(populate_existing=True))
        actor = operated_by or "system:source-import"
        for override in overrides:
            old_part_id, new_part_id = rebindings[override.line_id]
            before_price = {
                "line_id": override.line_id, "part_id": old_part_id,
                "unit_cost_ex_tax": str(override.unit_cost_ex_tax),
                "unit_cost_inc_tax": str(override.unit_cost_inc_tax),
                "reason": override.reason, "active": override.active,
                "version": override.version, "updated_by": override.updated_by,
            }
            override.active = False
            override.version += 1
            override.updated_by = actor
            session.add(SysAuditLog(
                entity_type="maintenance_manual_cost_override", entity_id=override.id,
                action="retire_for_identity_change", operated_by=actor,
                reason=f"原件 PN 身份变化，停用旧身份人工成本（batch {batch_id}）",
                before_json=before_price,
                after_json={**before_price, "part_id": new_part_id, "active": False,
                            "version": override.version, "updated_by": actor,
                            "batch_id": batch_id},
            ))

    changed_keys = set()
    # transform 保留原件行，重复 raw_line_id 可能跨 SQL chunk 出现。
    # 新反馈按原始身份取并集，沿用本批曾发生有效差异的 changed_keys 语义；
    # 不改变既有 SQL、审计、旧同键命中计数或 revision 失效判定。
    protected_keys: set = set()
    protected_field_keys: dict[str, set] = {}
    legacy_review_keys: set = set()
    entries = []
    for r in rows:
        prev = before_by_key.get(r[key_name])
        if prev is None:
            changed_keys.add(r[key_name])
            continue
        eid, before, override, edited_source = prev
        protection_state = {
            "raw_line_id": r[key_name], "edited_source": edited_source,
            "manual_override": override,
        }
        after = {c: r.get(c) for c in update_cols}
        # 有效值与 SQL SET 使用同一公共保护规则，审计不能伪记被保护拦下的值。
        effective_before = dict(before)
        effective_after = dict(after)
        blocked_fields = []
        for c in update_cols:
            if protection.is_field_protected(c, **protection_state):
                effective_after[c] = before.get(c)
                if (c not in _AUDIT_IGNORE
                        and _cmp_value(c, before.get(c)) != _cmp_value(c, after.get(c))):
                    blocked_fields.append(c)
        if blocked_fields:
            protected_keys.add(r[key_name])
            for c in blocked_fields:
                protected_field_keys.setdefault(c, set()).add(r[key_name])
            if protection.is_legacy_review(
                raw_line_id=r[key_name], edited_source=edited_source,
            ):
                legacy_review_keys.add(r[key_name])
        changed = any(
            _cmp_value(c, effective_before.get(c)) != _cmp_value(c, effective_after.get(c))
            for c in update_cols if c not in _AUDIT_IGNORE
        )
        if audit is not None and changed:
            entries.append((eid,
                            {c: _jsonable(v) for c, v in effective_before.items()},
                            {c: _jsonable(v) for c, v in effective_after.items()}))
        if changed:
            changed_keys.add(r[key_name])
    if audit is not None and entries:
        op_by, b_id = audit
        _audit_overwrites(session, "import_overwrite", FMaintenanceLine.__tablename__,
                          entries, op_by, b_id)
    feedback.update(
        semantic_updated=len(changed_keys & before_by_key.keys()),
        unchanged=len(before_by_key.keys() - changed_keys),
        protected=len(protected_keys),
        protected_field_counts={c: len(keys) for c, keys in protected_field_keys.items()},
        legacy_review=len(legacy_review_keys),
    )
    return {"inserted": unique_rows - existing, "updated": existing, "skipped": 0,
            "changed_keys": changed_keys, **feedback}


def _upsert_facts(session: Session, model, rows: list[dict], conflict_col,
                  update_cols: list[str] | None = None, audit: tuple | None = None,
                  track_changed: bool = False,
                  compare_subset: dict[str, frozenset] | None = None) -> dict:
    """事实表幂等写入。

    - update_cols=None(默认 skip)：ON CONFLICT DO NOTHING；返回 {inserted, skipped}。
    - update_cols=列名列表(upsert 修复模式)：ON CONFLICT DO UPDATE 这些字段；
      预先点一下已存在的键以区分新增/更新；返回 {inserted, updated}。
    - audit=(operated_by, batch_id)（仅 upsert 有意义）：覆盖既有行时把 before/after 写 SysAuditLog，
      只记业务字段确有变化的行（忽略 import_batch_id），供「后到覆盖先到」回溯（🥉/§3）。
    - track_changed=True：额外返回 changed_keys——本批发生**语义**写入的冲突键集合
      （新插入，或 upsert 后业务字段确有变化；import_batch_id 等每批必变的非业务
      字段单独变化不算）。供调用方做「事实变了才失效下游缓存」的精确判定。
    - compare_subset={列: 允许集}：该列在 changed_keys 判定中只比较导入自有的
      子集。anomaly_flags 是混合所有权列——导入写 import 期 flag，recompute
      会叠加派生 flag；全量比较会把「重导清掉派生 flag」误判为业务变化。
      audit 留痕仍按原值全量比较（既有语义不变）。
    """
    if not rows:
        return {"inserted": 0, "updated": 0, "skipped": 0, "changed_keys": set()}
    if update_cols is None:
        inserted = 0
        changed_keys: set = set()
        for chunk in _chunks(rows):
            stmt = pg_insert(model).values(chunk).on_conflict_do_nothing(index_elements=[conflict_col])
            got = session.execute(stmt.returning(conflict_col)).all()
            inserted += len(got)
            if track_changed:
                changed_keys.update(r[0] for r in got)
        return {"inserted": inserted, "updated": 0, "skipped": len(rows) - inserted,
                "changed_keys": changed_keys}

    def _cmp_value(col: str, value):
        """changed_keys 判定用的归一值：compare_subset 命中的列只留导入自有子集。"""
        if compare_subset and col in compare_subset:
            return sorted(v for v in (value or []) if v in compare_subset[col])
        return value

    # upsert 模式
    key_name = conflict_col.name
    keys = [r[key_name] for r in rows]
    before_by_key: dict = {}
    if audit is not None or track_changed:
        # 取既有行 id + 旧值（存原值，比较按数值/对象，避免 Decimal 标度误判）
        sel_cols = [conflict_col, model.id, *[getattr(model, c) for c in update_cols]]
        for chunk in _chunks(keys):
            for row in session.execute(select(*sel_cols).where(conflict_col.in_(chunk))).all():
                m = row._mapping
                before_by_key[m[key_name]] = (m["id"], {c: m[c] for c in update_cols})
        existing = len(before_by_key)
    else:
        existing = 0
        for chunk in _chunks(keys):
            existing += session.scalar(
                select(func.count()).select_from(model).where(conflict_col.in_(chunk))
            ) or 0
    for chunk in _chunks(rows):
        stmt = pg_insert(model).values(chunk)
        set_ = {c: getattr(stmt.excluded, c) for c in update_cols}
        session.execute(stmt.on_conflict_do_update(index_elements=[conflict_col], set_=set_))
    changed_keys = set()
    entries = []
    if audit is not None or track_changed:
        for r in rows:
            prev = before_by_key.get(r[key_name])
            if prev is None:
                changed_keys.add(r[key_name])      # 新插入：必然是语义写入
                continue
            eid, before = prev          # before: 原值（Decimal/date/...）
            after = {c: r.get(c) for c in update_cols}
            if audit is not None and any(
                _cmp_value(c, before.get(c)) != _cmp_value(c, after.get(c))
                for c in update_cols if c not in _AUDIT_IGNORE
            ):
                entries.append((eid, {c: _jsonable(v) for c, v in before.items()},
                                {c: _jsonable(v) for c, v in after.items()}))
            if track_changed and any(
                _cmp_value(c, before.get(c)) != _cmp_value(c, after.get(c))
                for c in update_cols if c not in _AUDIT_IGNORE
            ):
                changed_keys.add(r[key_name])
    if audit is not None and entries:
        op_by, b_id = audit
        _audit_overwrites(session, "import_overwrite", model.__tablename__, entries, op_by, b_id)
    return {"inserted": len(rows) - existing, "updated": existing, "skipped": 0,
            "changed_keys": changed_keys if track_changed else set()}


# 可更新字段(upsert 修复模式)：排除主键 raw_*_id 与利润派生字段(recompute 专属)
_PURCHASE_ORDER_UPD = ["order_no", "order_date", "purchaser", "supplier_id",
                        "linked_sales_order_no", "linked_maintenance_order_no",
                        "source_type", "source_type_raw",
                        "amount_ex_tax", "tax_rate", "is_tax_inclusive", "tax_amount",
                        "amount_inc_tax", "data_status", "import_batch_id"]
_PURCHASE_LINE_UPD = ["order_id", "line_no", "part_id", "pn_std", "pn_raw", "description",
                       "brand", "machine_or_part", "unit", "qty", "unit_price", "line_amount",
                       "recent_purchase_price", "anomaly_flags", "import_batch_id"]
_SALES_ORDER_UPD = ["order_no", "order_date", "salesperson", "customer_id",
                     "business_type", "warehouse", "amount_ex_tax", "tax_rate",
                     "is_tax_inclusive", "tax_amount", "amount_inc_tax",
                     "data_status", "import_batch_id"]
_SALES_LINE_UPD = ["order_id", "line_no", "part_id", "pn_std", "pn_raw", "description",
                    "brand", "category_major", "category_minor", "machine_or_part", "unit",
                    "qty", "unit_price", "line_amount", "generic_product", "serial_numbers",
                    "anomaly_flags", "import_batch_id"]
# 维保：legacy 成本、双税成本及 reference_* provenance 均由
# maintenance_cost.recompute 独占回填；导入修复不得覆盖。
# 展示补全列（plan v1.3 §3）加入白名单：快照重传可刷新展示列，成本列继续排除。
_MAINT_ORDER_UPD = ["order_no", "order_date", "linked_sales_order_no", "project_raw",
                     "project_std", "customer_id", "end_customer", "demand_type",
                     "business_type", "salesperson", "warehouse", "maint_start", "maint_end",
                     "data_status", "import_batch_id",
                     *mapping.MAINTENANCE_HEAD_DISPLAY_FIELDS]
_MAINT_LINE_UPD = ["order_id", "line_no", "part_id", "pn_std", "pn_raw", "description",
                    "qty", "return_qty", "serial_numbers", "anomaly_flags", "import_batch_id",
                    "adjust_warehouse_raw",
                    *mapping.MAINTENANCE_LINE_DISPLAY_FIELDS]

# D-0050：WBDD 更新白名单按源列存在性收窄。仅“源列缺失”跳过该字段；源列存在
# 但空白仍由 excluded/NULL 覆盖（保留 D-26 地址显式清空与既有空白规则）。
_MAINT_ORDER_SOURCE_DEPS = {
    "customer_id": "customer_name",
    "project_std": "project_raw",
}
_MAINT_ORDER_ALWAYS_UPD = {"import_batch_id"}
_MAINT_LINE_SOURCE_DEPS = {
    "part_id": "pn_raw",
    "pn_std": "pn_raw",
    "pn_raw": "pn_raw",
    "adjust_warehouse_raw": "adjust_warehouse_flag",
}
_MAINT_LINE_ALWAYS_UPD = {"import_batch_id", "anomaly_flags", "order_id"}


def _mask_maintenance_update_cols(update_cols: list[str],
                                  present: frozenset[str] | None,
                                  deps: dict[str, str],
                                  always: set[str],
                                  keep: tuple[str, ...] = ()) -> list[str]:
    """按本文件实际提供的源字段收窄 WBDD 更新列；None=旧调用方，保持全量。"""
    if present is None:
        return update_cols
    return [
        column for column in update_cols
        if column in always or column in keep or column in present
        or deps.get(column) in present
    ]


def load(session: Session, result: TransformResult, batch_id: int, snapshot_date: date,
         mode: str = "skip", operated_by: str | None = None,
         audit_overwrites: bool = False,
         maintenance_lock_envelope: MaintenanceImportLockEnvelope | None = None, expected_void_fingerprint: str | None = None) -> dict:
    if result.file_type == mapping.INVENTORY:
        return _load_inventory(session, result, batch_id, snapshot_date,
                               operated_by, audit_overwrites)
    if result.file_type == mapping.MAINTENANCE:
        return _load_maintenance(
            session,
            result,
            batch_id,
            mode,
            operated_by,
            audit_overwrites,
            maintenance_lock_envelope,
        )
    if result.file_type == mapping.EXPENSE:
        return _load_expense(session, result, batch_id, mode, operated_by, audit_overwrites, expected_void_fingerprint=expected_void_fingerprint)
    return _load_orders(session, result, batch_id, mode, operated_by, audit_overwrites)


def _wbdd_raw_ids_linked_to_sales(session: Session, sales_order_nos) -> list[str]:
    """XSDD 回退层（boss board #51）的桥：销售单号 → 挂靠它的 WBDD raw_order_id。"""
    nos = sorted({str(n) for n in sales_order_nos if n})
    if not nos:
        return []
    out: list[str] = []
    for chunk in _chunks(nos):
        out.extend(session.scalars(
            select(FMaintenanceOrder.raw_order_id).where(
                FMaintenanceOrder.linked_sales_order_no.in_(chunk),
            )
        ))
    return out


def _backfill_sales_tax_columns(session: Session, order_rows: list[dict],
                                inserted_raw_ids: set) -> int:
    """skip 模式补 NULL：已存在销售单的含税三件套（D-41）仅在库内为 NULL 时填入本文件值。

    语义与既有列完全一致地保守：只写三个新列，绝不触碰其余列与
    import_batch_id（ON CONFLICT 的 SET 只含这三列）；新插入的单
    （inserted_raw_ids）已带同值，跳过以免多算。按列各发一条 UPDATE
    （WHERE 限定该列确实要从 NULL 变非 NULL），RETURNING 行数按列累计 =
    真实补齐的列数。
    """
    tax_cols = ("is_tax_inclusive", "tax_amount", "amount_inc_tax")
    existing_rows = [r for r in order_rows if r["raw_order_id"] not in inserted_raw_ids]
    if not existing_rows:
        return 0
    filled = 0
    for chunk in _chunks(existing_rows):
        minimal = [{"raw_order_id": r["raw_order_id"], "order_no": r["order_no"],
                    "import_batch_id": r["import_batch_id"],
                    **{c: r[c] for c in tax_cols}} for r in chunk]
        for col in tax_cols:
            stmt = pg_insert(FSalesOrder).values(minimal)
            col_attr = getattr(FSalesOrder, col)
            coalesced = func.coalesce(col_attr, getattr(stmt.excluded, col))
            stmt = stmt.on_conflict_do_update(
                index_elements=[FSalesOrder.raw_order_id],
                set_={col: coalesced},
                where=col_attr.is_distinct_from(coalesced))
            # 按列统计：RETURNING 行数 = 该列真实从 NULL 补齐的单数
            filled += len(session.execute(
                stmt.returning(FSalesOrder.raw_order_id)).all())
    return filled


def _write_sales_reconciliation_snapshots(session: Session, result: TransformResult,
                                          batch_id: int, oid_map: dict[str, int],
                                          source: str = SOURCE_IMPORT) -> tuple[int, int]:
    """按 D-40 为本批次每个销售订单记一条快照观测，返回 (新增, 同批次已存在跳过)。

    (raw_order_id, import_batch_id) 唯一 → ON CONFLICT DO NOTHING：同一批次重放
    不产生重复行；不同批次各记一条（即使内容相同——A→B→A 不被内容去重吞掉，
    content_hash 仅供识别内容变化/报告）。金额空单元格一律 NULL（哈希与落库
    同形）。import_batch_id 即本观测所属批次；sales_order_id 关联当前订单
    行（订单在本事务已写入/已存在，导入路径必可解析）。行内容由
    sales_reconciliation.snapshot_rows_from_orders 统一构造（#396 S5，与历史
    原件回填同一事实源）；回填侧插入策略不同（先筛 existing），行内容一致。
    """
    rows = snapshot_rows_from_orders(
        result.orders, batch_id=batch_id, source=source, oid_map=oid_map)
    inserted = 0
    for chunk in _chunks(rows):
        stmt = pg_insert(FSalesReconciliationSnapshot).values(chunk).on_conflict_do_nothing(
            index_elements=[FSalesReconciliationSnapshot.raw_order_id,
                            FSalesReconciliationSnapshot.import_batch_id])
        inserted += len(session.execute(
            stmt.returning(FSalesReconciliationSnapshot.id)).all())
    return inserted, len(rows) - inserted


def _load_orders(session: Session, result: TransformResult, batch_id: int,
                 mode: str = "skip", operated_by: str | None = None,
                 audit_overwrites: bool = False) -> dict:
    upsert = (mode == "upsert")
    # 仅 upsert(覆盖)模式需留痕；skip 模式 ON CONFLICT DO NOTHING 不覆盖既有行
    audit = (operated_by, batch_id) if (upsert and audit_overwrites) else None
    is_sales = result.file_type == mapping.SALES
    # 0) K3 sales fallback：合同台账缺位项目的合同额证据来自挂靠 XSDD 的销售事实
    #    （boss board 回退层），销售头/行的业务字段实际变化使归属项目旧总表
    #    stale——与 WBDD 路径同一规则：先 probe+排序预锁 state，写后复核+bump。
    #    采购不写 V2 可见的项目合同/成本事实（成本只经 maintenance_cost.recompute
    #    派生，由 recompute 同事务 bump 覆盖），故此路径不挂 workbook 失效。
    linked_wbdd_raw_ids: list[str] = []
    prelocked_states: dict = {}
    previous_order_no_by_raw: dict[str, str] = {}
    previous_line_order_no_by_raw: dict[str, str] = {}
    if is_sales:
        incoming_order_raw_ids = sorted(result.orders)
        if incoming_order_raw_ids:
            previous_order_no_by_raw = dict(session.execute(
                select(FSalesOrder.raw_order_id, FSalesOrder.order_no).where(
                    FSalesOrder.raw_order_id.in_(incoming_order_raw_ids)
                )
            ).all())
        incoming_line_raw_ids = sorted(
            str(line["raw_line_id"])
            for line in result.lines
            if line.get("raw_line_id")
        )
        if incoming_line_raw_ids:
            previous_line_order_no_by_raw = dict(session.execute(
                select(FSalesLine.raw_line_id, FSalesOrder.order_no)
                .join(FSalesOrder, FSalesOrder.id == FSalesLine.order_id)
                .where(FSalesLine.raw_line_id.in_(incoming_line_raw_ids))
            ).all())
        # 同一 raw_order_id/raw_line_id 可在 upsert 中被修正到新销售单号。
        # 旧单号的回退证据会同时消失，故预锁集合必须覆盖 old+new；只锁新单号
        # 会漏掉仍引用旧单号的 WBDD 项目，使旧工作簿继续显示过期合同额。
        candidate_order_nos = {
            str(order["order_no"])
            for order in result.orders.values()
            if order.get("order_no")
        } | set(previous_order_no_by_raw.values()) | set(previous_line_order_no_by_raw.values())
        linked_wbdd_raw_ids = _wbdd_raw_ids_linked_to_sales(
            session, candidate_order_nos)
        prelocked_states = _prelock_workbook_states(session, linked_wbdd_raw_ids)
    # 1) 商品身份解析（别名/合并重定向 + 建档）+ alias
    resolution, new_parts = _resolve_line_parts(session, result.lines, is_sales)
    _upsert_aliases(session, result.lines, resolution)

    # 2) 供应商 / 客户
    orders = result.orders
    if is_sales:
        cust_rows = [{
            "name_raw": o["customer_name"], "name_normalized": o["customer_name"],
            "customer_type": o.get("customer_type"), "customer_source": o.get("customer_source"),
            "city": o.get("customer_city"),
        } for o in orders.values() if o.get("customer_name")]
        cust_id = _upsert_named_dim(session, DimCustomer, cust_rows,
                                    ["name_normalized", "customer_type", "customer_source", "city"])
    else:
        sup_rows = [{
            "name_raw": o["supplier_name_raw"], "name_normalized": o["supplier_name_normalized"],
            "supplier_code": o.get("supplier_code"), "supplier_type": o.get("supplier_type"),
            "source_channel": o.get("supplier_source_channel"),
        } for o in orders.values() if o.get("supplier_name_raw")]
        sup_id = _upsert_named_dim(session, DimSupplier, sup_rows,
                                   ["name_normalized", "supplier_code", "supplier_type",
                                    "source_channel"])

    # 3) 订单头
    order_model = FSalesOrder if is_sales else FPurchaseOrder
    order_rows = []
    for o in orders.values():
        base = {
            "raw_order_id": o["raw_order_id"], "order_no": o["order_no"],
            "order_date": o["order_date"], "amount_ex_tax": o["amount_ex_tax"],
            "tax_rate": o["tax_rate"], "data_status": o["data_status"],
            "import_batch_id": batch_id,
        }
        if is_sales:
            base.update({
                "salesperson": o.get("salesperson"),
                "customer_id": cust_id.get(o.get("customer_name")),
                "business_type": o.get("business_type"), "warehouse": o.get("warehouse"),
                # D-41 含税三件套：插入即写；upsert 经 _SALES_ORDER_UPD 覆盖；
                # skip 对既有单只补 NULL（_backfill_sales_tax_columns），不动非空值。
                "is_tax_inclusive": o.get("is_tax_inclusive"),
                "tax_amount": o.get("tax_amount"),
                "amount_inc_tax": o.get("amount_inc_tax"),
            })
        else:
            base.update({
                "purchaser": o.get("purchaser"),
                "supplier_id": sup_id.get(o.get("supplier_name_raw")),
                "source_type": o.get("source_type"), "source_type_raw": o.get("source_type_raw"),
                "linked_sales_order_no": o.get("linked_sales_order_no"),
                "linked_maintenance_order_no": o.get("linked_maintenance_order_no"),
                "is_tax_inclusive": o.get("is_tax_inclusive"),
                "tax_amount": o.get("tax_amount"),
                "amount_inc_tax": o.get("amount_inc_tax"),
            })
        order_rows.append(base)
    order_upd_cols = (_SALES_ORDER_UPD if is_sales else _PURCHASE_ORDER_UPD) if upsert else None
    order_stats = _upsert_facts(session, order_model, order_rows, order_model.raw_order_id,
                                order_upd_cols, audit=audit, track_changed=is_sales)
    # raw_order_id -> id（含已存在的）
    raw_ids = [o["raw_order_id"] for o in orders.values()]
    oid_map = dict(session.execute(
        select(order_model.raw_order_id, order_model.id).where(order_model.raw_order_id.in_(raw_ids))
    ).all())

    # 3.5) D-40/D-41 销售单增量：skip 模式给既有单的含税三件套只补 NULL；
    #      文件带对账区列时（skip 与 upsert 都）为每单追加快照。
    sales_tax_backfilled = 0
    recon_stats: dict = {}
    if is_sales:
        write_sales_receivable(session, orders, batch_id)
        if not upsert:
            sales_tax_backfilled = _backfill_sales_tax_columns(
                session, order_rows, set(order_stats["changed_keys"]))
        if result.has_reconciliation_columns:
            inserted, skipped_same_batch = _write_sales_reconciliation_snapshots(
                session, result, batch_id, oid_map)
            # skipped_same_batch：同批次已存在的观测数——正常导入每批新建、
            # 文件内每单聚合为一条，恒为 0；仅同批次重放（防御路径）时非 0
            recon_stats = {"sales_recon_snapshots_inserted": inserted,
                           "sales_recon_snapshots_skipped_same_batch": skipped_same_batch}
        else:
            recon_stats = {"sales_recon_snapshots_missing_columns": len(orders)}
        # 对账区坏值警告（#396 S10）：行/单已照常入库、仅对账字段置 NULL，
        # 不计 fact_rows_error（软标记），行级计数单列供报告展示
        recon_stats["reconciliation_value_warnings"] = sum(
            1 for e in result.errors
            if e.error_type in ("bad_reconciliation_amount",
                                "bad_source_modified_time"))

    else:
        for field in mapping.PURCHASE_TAIL_PAYMENT_COLUMNS.values():
            write_order_amount_snapshot(
                session, FPurchaseOrder.__table__, orders, batch_id,
                field, field.removesuffix("_amount") + "_batch_id",
            )

    # 4) 明细行
    line_model = FSalesLine if is_sales else FPurchaseLine
    line_rows = []
    for ln in result.lines:
        base = {
            "raw_line_id": ln["raw_line_id"], "order_id": oid_map[ln["_order_raw_id"]],
            "line_no": ln["line_no"], "part_id": resolution[ln["pn_raw"]][0],
            "pn_std": ln["pn_std"], "pn_raw": ln["pn_raw"],
            "description": ln["description"], "brand": ln["brand"],
            "machine_or_part": ln["machine_or_part"], "unit": ln["unit"],
            "qty": ln["qty"], "unit_price": ln["unit_price"], "line_amount": ln["line_amount"],
            "anomaly_flags": ln["anomaly_flags"], "import_batch_id": batch_id,
        }
        if is_sales:
            base.update({
                "category_major": ln.get("category_major"), "category_minor": ln.get("category_minor"),
                "generic_product": ln.get("generic_product"), "serial_numbers": ln.get("serial_numbers"),
            })
        else:
            base["recent_purchase_price"] = ln["recent_purchase_price"]
        line_rows.append(base)
    line_upd_cols = (_SALES_LINE_UPD if is_sales else _PURCHASE_LINE_UPD) if upsert else None
    line_stats = _upsert_facts(session, line_model, line_rows, line_model.raw_line_id,
                               line_upd_cols, audit=audit, track_changed=is_sales,
                               compare_subset=(
                                   {"anomaly_flags": _ORDER_LINE_IMPORT_FLAGS}
                                   if is_sales else None
                               ))

    # 5) sales fallback 失效：变化单号 → 挂靠 WBDD → 归属项目各 bump 一次（写后复核
    #    发现预锁集合外项目则 fail closed 整批回滚，见 _bump_workbooks_for_changed_orders）。
    bumped_projects: list[str] = []
    if is_sales:
        line_order_raw = {ln["raw_line_id"]: ln["_order_raw_id"] for ln in result.lines}
        current_order_no_by_raw = dict(session.execute(
            select(FSalesOrder.raw_order_id, FSalesOrder.order_no).where(
                FSalesOrder.raw_order_id.in_(sorted(line_order_raw.values()))
            )
        ).all())
        current_line_order_no_by_raw = dict(session.execute(
            select(FSalesLine.raw_line_id, FSalesOrder.order_no)
            .join(FSalesOrder, FSalesOrder.id == FSalesLine.order_id)
            .where(FSalesLine.raw_line_id.in_(sorted(line_order_raw)))
        ).all()) if line_order_raw else {}
        changed_nos: set[str] = set()
        for raw in order_stats["changed_keys"]:
            if current := current_order_no_by_raw.get(raw):
                changed_nos.add(current)
            if previous := previous_order_no_by_raw.get(raw):
                changed_nos.add(previous)
        for raw_line_id in line_stats["changed_keys"]:
            # skip 模式可能保留既有 header，却插入一个来自“新单号”文件的
            # 新 line；此时 input order_no 不是数据库真正 parent。必须读回
            # current parent，不能按 incoming payload 推断。
            if current := current_line_order_no_by_raw.get(raw_line_id):
                changed_nos.add(current)
            if previous := previous_line_order_no_by_raw.get(raw_line_id):
                changed_nos.add(previous)
        bumped_projects = _bump_workbooks_for_changed_orders(
            session,
            prelocked=prelocked_states,
            source_order_ids=linked_wbdd_raw_ids,
            changed_source_order_ids=_wbdd_raw_ids_linked_to_sales(session, changed_nos),
        )

    counts = {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": line_stats["inserted"],
        "fact_rows_updated": line_stats["updated"],
        "fact_rows_skipped": line_stats["skipped"],
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "orders_inserted": order_stats["inserted"],
        "orders_updated": order_stats["updated"],
        "import_mode": mode,
        "new_parts": new_parts,
        "workbook_projects_bumped": len(bumped_projects),
    }
    if is_sales:
        counts.update(recon_stats)
        counts["sales_tax_columns_backfilled"] = sales_tax_backfilled
    return counts


def _maintenance_updates_xsdd(result: TransformResult) -> bool:
    """修复模式是否会把销售单号写进 SET，从而触发认领。"""
    present = None
    if result.present_fields is not None:
        present = result.present_fields.get("head")
    return "linked_sales_order_no" in _mask_maintenance_update_cols(
        _MAINT_ORDER_UPD, present, _MAINT_ORDER_SOURCE_DEPS, _MAINT_ORDER_ALWAYS_UPD,
    )


def _lock_import_data_change(session: Session) -> None:
    from sqlalchemy import text

    from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY

    session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {"k": DATA_CHANGE_ADVISORY_LOCK_KEY},
    )


def _xsdd_owner_project_ids(session: Session, result: TransformResult) -> set[str]:
    """D-0054：写销售单号之前，把可能改挂到的既有项目并进同一把 state 锁。"""
    from app.models.maintenance_project import MaintenanceProjectXsdd
    from app.services import maintenance_project_identity as identity

    norms = sorted({
        norm
        for order in result.orders.values()
        if (norm := identity.normalize_xsdd(order.get("linked_sales_order_no")))
    })
    if not norms:
        return set()
    _lock_import_data_change(session)
    identity.lock_xsdd_identities(session, norms)
    project_ids = set(session.scalars(
        select(MaintenanceProjectXsdd.project_id).where(
            MaintenanceProjectXsdd.xsdd_norm.in_(norms)
        )
    ))
    for xsdd in norms:
        project_ids.update(identity.evidence_project_ids(session, xsdd))
    return project_ids


def _assignment_snapshot(row: MaintenanceSourceOrderAssignment) -> dict:
    return {
        "assignment_id": row.assignment_id,
        "source_order_id": row.source_order_id,
        "project_id": row.project_id,
        "is_active": row.is_active,
        "version": row.version,
    }


def _import_operator(operated_by: str | None) -> str:
    operator = (operated_by or "system").strip()[:64]
    return operator or "system"


def _append_xsdd_conflict_errors(result: TransformResult, blocked: set[str]) -> int:
    """销售单落在多个项目上：按源行留下中文说明，调用方跳过这些需求单。"""
    if not blocked:
        return 0
    rows_by_order: dict[str, list[int]] = {}
    for line in result.lines:
        raw_id = line.get("_order_raw_id")
        if raw_id in blocked:
            rows_by_order.setdefault(raw_id, []).append(int(line.get("_row_no") or 0))
    count = 0
    for raw_id in sorted(blocked):
        order = result.orders.get(raw_id) or {}
        order_no = order.get("order_no") or raw_id
        xsdd = order.get("linked_sales_order_no") or ""
        detail = (
            f"需求单 {order_no} 的销售单 {xsdd or '（空）'} 同时归属多个项目，"
            "无法确定应改挂到哪一个项目，本行未导入，同文件其余行继续处理"
        )
        row_nos = rows_by_order.get(raw_id) or [int(order.get("_source_row_no") or 0)]
        raw = {
            "raw_order_id": raw_id,
            "order_no": order_no,
            "linked_sales_order_no": xsdd or None,
        }
        for row_no in row_nos:
            result.errors.append(ErrorRec(
                row_no, "xsdd_project_conflict", detail, raw,
            ))
            count += 1
    return count


def _detach_orders_for_xsdd_remount(
    session: Session,
    result: TransformResult,
    *,
    prelocked: dict,
    batch_id: int,
    operated_by: str | None,
) -> tuple[set[str], list[dict]]:
    """只规划改挂，不在这里摘挂载。

    多项目归属整单留在库内原样。真正摘下旧挂载发生在该单自己的写入保存点里，
    这样某一行写入失败时旧项目上的其他需求单不会被一起归档。
    返回（不导入的 raw_order_id，改挂计划）。
    """
    from app.models.maintenance_project import MaintenanceProject
    from app.services import maintenance_project_identity as identity

    incoming = {
        str(order["raw_order_id"]): order
        for order in result.orders.values()
        if order.get("raw_order_id")
    }
    if not incoming:
        return set(), []
    raw_ids = sorted(incoming)
    locked_orders = {
        row.raw_order_id: row
        for row in session.scalars(
            select(FMaintenanceOrder)
            .where(FMaintenanceOrder.raw_order_id.in_(raw_ids))
            .order_by(FMaintenanceOrder.raw_order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    locked_assignments = {
        row.source_order_id: row
        for row in session.scalars(
            select(MaintenanceSourceOrderAssignment)
            .where(
                MaintenanceSourceOrderAssignment.source_order_id.in_(raw_ids),
                MaintenanceSourceOrderAssignment.is_active.is_(True),
            )
            .order_by(MaintenanceSourceOrderAssignment.source_order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    blocked: set[str] = set()
    pending: list[tuple] = []
    for raw_id in raw_ids:
        order_in = incoming[raw_id]
        incoming_xsdd = order_in.get("linked_sales_order_no")
        existing = locked_orders.get(raw_id)
        try:
            owner = identity.resolve_xsdd_project(session, incoming_xsdd)
        except identity.XsddProjectConflict:
            # 号码没变也要拦住：历史多归属不能借同号重导继续写入。
            blocked.add(raw_id)
            continue
        if (
            existing is not None
            and identity.normalize_xsdd(existing.linked_sales_order_no)
            == identity.normalize_xsdd(incoming_xsdd)
        ):
            continue
        if existing is None or owner is None:
            continue
        assignment = locked_assignments.get(raw_id)
        if assignment is None or owner == assignment.project_id:
            continue
        if owner not in prelocked:
            raise WorkbookInvalidationConflictError(
                "需求单改挂的目标项目不在导入预锁范围内，本次已整体回滚，请重试："
                f"{owner}"
            )
        pending.append((existing, assignment, owner, incoming_xsdd))
    if not pending:
        return blocked, []

    project_ids = {item[1].project_id for item in pending} | {item[2] for item in pending}
    names = dict(session.execute(
        select(MaintenanceProject.project_id, MaintenanceProject.display_name).where(
            MaintenanceProject.project_id.in_(sorted(project_ids))
        )
    ).all())
    public: list[dict] = []
    for existing, assignment, _owner, incoming_xsdd in pending:
        before = _assignment_snapshot(assignment)
        public.append({
            "order_no": existing.order_no,
            "raw_order_id": existing.raw_order_id,
            "old_xsdd": existing.linked_sales_order_no,
            "old_project_id": before["project_id"],
            "old_project_name": names.get(before["project_id"]),
            "new_xsdd": incoming_xsdd,
            "new_project_id": _owner,
            "new_project_name": names.get(_owner),
            "_assignment_id": assignment.assignment_id,
        })
    return blocked, public


def _deactivate_planned_assignment(
    session: Session,
    remount: dict,
    *,
    batch_id: int,
    operated_by: str | None,
) -> None:
    """摘下这一张需求单的旧挂载。旧项目上的其他需求单保持原挂载，项目本身不归档。"""
    from app.models.maintenance_project import MaintenanceProjectAuditLog

    assignment = session.get(
        MaintenanceSourceOrderAssignment,
        remount["_assignment_id"],
        with_for_update=True,
    )
    if assignment is None or not assignment.is_active:
        return
    if assignment.project_id != remount["old_project_id"]:
        raise WorkbookInvalidationConflictError(
            "需求单原项目挂载在导入期间发生变化，本次已整体回滚，请重试"
        )
    operator = _import_operator(operated_by)
    reason = f"需求单导入：上传文件把该单改挂到销售单已归属的项目（batch {batch_id}）"
    before = _assignment_snapshot(assignment)
    assignment.is_active = False
    assignment.version += 1
    assignment.archived_by = operator
    assignment.archived_at = datetime.now(timezone.utc)
    session.flush()
    session.add(MaintenanceProjectAuditLog(
        project_id=assignment.project_id,
        entity_type="source_order_assignment",
        entity_id=assignment.assignment_id,
        action="reassign_out",
        before_json=before,
        after_json=_assignment_snapshot(assignment),
        reason=reason,
        operated_by=operator,
    ))


def _public_remount(remount: dict) -> dict:
    return {key: value for key, value in remount.items() if not key.startswith("_")}


def _append_row_write_errors(result: TransformResult, failed_ids: set[str]) -> int:
    """非 23514 的写入失败只丢本单，不把数据库异常原文回给上传人。"""
    count = 0
    rows_by_order: dict[str, list[int]] = {}
    for line in result.lines:
        raw_id = line.get("_order_raw_id")
        if raw_id in failed_ids:
            rows_by_order.setdefault(raw_id, []).append(int(line.get("_row_no") or 0))
    for raw_id in sorted(failed_ids):
        order = result.orders.get(raw_id) or {}
        order_no = order.get("order_no") or raw_id
        detail = (
            f"需求单 {order_no} 写入时发生数据错误，本行未导入，同文件其余行继续处理"
        )
        row_nos = rows_by_order.get(raw_id) or [int(order.get("_source_row_no") or 0)]
        raw = {"raw_order_id": raw_id, "order_no": order_no}
        for row_no in row_nos:
            result.errors.append(ErrorRec(row_no, "row_write_failed", detail, raw))
            count += 1
    return count


def _is_xsdd_single_owner_db_error(exc: BaseException) -> bool:
    from app.services.maintenance_project_identity import is_xsdd_single_owner_violation

    return is_xsdd_single_owner_violation(exc)


def _isolated_maintenance_upsert(
    session: Session,
    rows: list[dict],
    *,
    write_group,
) -> tuple[list[dict], set[str], dict | None, dict | None]:
    """一批写入放进保存点。23514 仍整批抛出；其他数据库错误拆到行后继续。

    统计只在保存点提交后返回，避免失败行把已回滚的写入算进回执。
    """
    from sqlalchemy.exc import DBAPIError

    if not rows:
        return [], set(), None, None
    try:
        with session.begin_nested():
            applied, order_part, line_part = write_group(rows)
        return applied, set(), order_part, line_part
    except DBAPIError as exc:
        if _is_xsdd_single_owner_db_error(exc):
            raise
        if len(rows) == 1:
            _log.warning(
                "maintenance order write isolated raw_order_id=%s",
                rows[0].get("raw_order_id"),
                exc_info=exc,
            )
            return [], {str(rows[0]["raw_order_id"])}, None, None
        mid = max(1, len(rows) // 2)
        left = _isolated_maintenance_upsert(
            session, rows[:mid], write_group=write_group,
        )
        right = _isolated_maintenance_upsert(
            session, rows[mid:], write_group=write_group,
        )
        return (
            left[0] + right[0],
            left[1] | right[1],
            _prefer_stats(left[2], right[2]),
            _prefer_stats(left[3], right[3]),
        )


def _prefer_stats(left: dict | None, right: dict | None) -> dict | None:
    if left is None:
        return right
    if right is None:
        return left
    return {"_parts": [left, right]}


def _iter_stats(stats: dict | None):
    if not stats:
        return
    if "_parts" in stats:
        for part in stats["_parts"]:
            yield from _iter_stats(part)
        return
    yield stats


def _attach_remounted_orders(
    session: Session,
    remounts: list[dict],
    *,
    batch_id: int,
    operated_by: str | None,
) -> None:
    """销售单号已经写成新值后，把需求单挂到该销售单所属项目。"""
    if not remounts:
        return
    from app.models.maintenance_project import MaintenanceProjectAuditLog
    from app.services import maintenance_warehouse

    operator = _import_operator(operated_by)
    reason = f"需求单导入：上传文件把该单改挂到销售单已归属的项目（batch {batch_id}）"
    for row in remounts:
        assignment = MaintenanceSourceOrderAssignment(
            assignment_id=str(uuid4()),
            source_order_id=row["raw_order_id"],
            project_id=row["new_project_id"],
            is_active=True,
            version=1,
            created_by=operator,
        )
        session.add(assignment)
        session.flush()
        session.add(MaintenanceProjectAuditLog(
            project_id=row["new_project_id"],
            entity_type="source_order_assignment",
            entity_id=assignment.assignment_id,
            action="assign",
            before_json=None,
            after_json=_assignment_snapshot(assignment),
            reason=reason,
            operated_by=operator,
        ))
    session.flush()
    maintenance_warehouse.reconcile_project_assignment_links(
        session,
        operated_by=operator,
        reason=reason,
        source_order_ids={row["raw_order_id"] for row in remounts},
    )


def _load_maintenance(session: Session, result: TransformResult, batch_id: int,
                      mode: str = "skip", operated_by: str | None = None,
                      audit_overwrites: bool = False,
                      lock_envelope: MaintenanceImportLockEnvelope | None = None) -> dict:
    """维保出库（WBDD）入库：与订单路径同套路——商品身份解析 + 客户维度 + 头/行幂等 upsert。

    成本回填字段不在 upsert 白名单内（maintenance_cost.recompute 专属），重导不冲成本。

    工作簿失效（K3）：WBDD 头/行业务字段的实际 insert/update 会让所有当前归属项目
    的旧总表 stale——upsert 前先 probe+排序预锁 workbook state，写后复核并在
    同事务对语义变化的归属项目各 bump 一次 revision（仅 import_batch_id 刷新不 bump）。
    """
    upsert = (mode == "upsert")
    audit = (operated_by, batch_id) if (upsert and audit_overwrites) else None
    # 0) 归属项目预锁必须先于任何 order/line 行锁（全局锁序：state → 事实行）
    incoming_line_raw_ids = sorted(
        str(line["raw_line_id"])
        for line in result.lines
        if line.get("raw_line_id")
    )
    previous_line_order_raw: dict[str, str] = {}
    if incoming_line_raw_ids:
        previous_line_order_raw = dict(session.execute(
            select(FMaintenanceLine.raw_line_id, FMaintenanceOrder.raw_order_id)
            .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
            .where(FMaintenanceLine.raw_line_id.in_(incoming_line_raw_ids))
        ).all())
    # raw_line_id 在 upsert 修复中可跨 WBDD 重挂；旧、新 parent 的项目都必须
    # 在事实行锁之前进入 state 预锁集合。
    source_order_ids = sorted(
        {o["raw_order_id"] for o in result.orders.values()}
        | set(previous_line_order_raw.values())
    )
    current_project_ids = _probe_assigned_project_ids(session, source_order_ids)
    target_project_ids = set(
        lock_envelope.target_project_ids if lock_envelope is not None else ()
    )
    # D-0054：新销售单的既有归属项目必须和当前挂载一起预锁，改挂后才能 bump。
    write_xsdd = upsert and _maintenance_updates_xsdd(result)
    remount_targets = _xsdd_owner_project_ids(session, result) if write_xsdd else set()
    prelocked_states = _project_ops.lock_workbook_states(
        session,
        project_ids=current_project_ids | target_project_ids | remount_targets,
    )
    if lock_envelope is not None:
        # 自动归属的既有目标也必须在事实行之前按 canonical 顺序锁住。
        # load 后的 apply 只能复用本信封，发现目标逃逸即整批 409 回滚。
        # PostgreSQL 不承诺一条 ``WHERE id IN (...) ORDER BY id FOR UPDATE``
        # 的实际加锁顺序；与 state 工具一致，逐 ID 获取项目锁，固定并发顺序。
        locked_projects = []
        for project_id in sorted(target_project_ids):
            project = session.scalar(
                select(MaintenanceProject)
                .where(MaintenanceProject.project_id == project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if project is not None:
                locked_projects.append(project)
        lock_envelope.states = {
            project_id: prelocked_states[project_id]
            for project_id in target_project_ids
            if project_id in prelocked_states
        }
        lock_envelope.projects = {
            project.project_id: project for project in locked_projects
        }
    # 商品、别名、客户与事实行放在同一张需求单的保存点里。某一行的 23502
    # 只能回滚这一行，不能在保存点之前把整文件写死。
    orders = result.orders
    customer_by_order = {
        o["raw_order_id"]: o.get("customer_name") for o in orders.values()
    }
    counted_parts: set[str] = set()

    # 3) 维保单头（客户 id 在该单保存点内解析）
    order_rows = [{
        "raw_order_id": o["raw_order_id"], "order_no": o["order_no"],
        "order_date": o["order_date"],
        "linked_sales_order_no": o.get("linked_sales_order_no"),
        "project_raw": o.get("project_raw"), "project_std": o.get("project_std"),
        "customer_id": None,
        "end_customer": o.get("end_customer"),
        "demand_type": o.get("demand_type"), "business_type": o.get("business_type"),
        "salesperson": o.get("salesperson"), "warehouse": o.get("warehouse"),
        "maint_start": o.get("maint_start"), "maint_end": o.get("maint_end"),
        "data_status": o["data_status"], "import_batch_id": batch_id,
        **{f: o.get(f) for f in mapping.MAINTENANCE_HEAD_DISPLAY_FIELDS},
    } for o in orders.values()]
    blocked_orders: set[str] = set()
    remounts: list[dict] = []
    xsdd_conflict_rows = 0
    row_write_failures = 0
    if write_xsdd:
        blocked_orders, remounts = _detach_orders_for_xsdd_remount(
            session,
            result,
            prelocked=prelocked_states,
            batch_id=batch_id,
            operated_by=operated_by,
        )
        xsdd_conflict_rows = _append_xsdd_conflict_errors(result, blocked_orders)
        if blocked_orders:
            order_rows = [
                row for row in order_rows if row["raw_order_id"] not in blocked_orders
            ]
    remount_by_id = {row["raw_order_id"]: row for row in remounts}
    # D-26: a missing/blank/conflicting address is not a request to clear it.
    # Split only the order update whitelist; INSERT still permits a NULL address.
    # The existing shared upsert/audit/change detection and lock order stay intact.
    address_write_ids = {
        raw_id for raw_id, patch in result.maintenance_address_patches.items()
        if patch.action in {"set", "clear"}
    }
    if not result.maintenance_address_patches:
        # Direct loader callers can still explicitly provide a nonempty address.
        address_write_ids = {o["raw_order_id"] for o in orders.values()
                             if o.get("receiver_address")}
    order_stats = {"inserted": 0, "updated": 0, "skipped": 0, "changed_keys": set()}
    present_fields = result.present_fields or {}
    present_head = present_fields.get("head")
    line_update_cols = _mask_maintenance_update_cols(
        _MAINT_LINE_UPD, present_fields.get("line"),
        _MAINT_LINE_SOURCE_DEPS, _MAINT_LINE_ALWAYS_UPD,
    )
    if upsert:
        line_stats = {
            "inserted": 0, "updated": 0, "skipped": 0, "changed_keys": set(),
            "semantic_updated": 0, "unchanged": 0, "protected": 0,
            "protected_field_counts": {}, "legacy_review": 0,
        }
    else:
        # skip 不评估人工保护；None 表示未评估，不能写成 0。
        line_stats = {
            "inserted": 0, "updated": 0, "skipped": 0, "changed_keys": set(),
            "semantic_updated": None, "unchanged": None, "protected": None,
            "protected_field_counts": None, "legacy_review": None,
        }
    successful_remounts: list[dict] = []

    def _line_rows_for(raw_ids: list[str], oid_map: dict, resolution: dict) -> list[dict]:
        wanted = set(raw_ids)
        return [{
            "raw_line_id": ln["raw_line_id"], "order_id": oid_map[ln["_order_raw_id"]],
            "line_no": ln["line_no"], "part_id": resolution[ln["pn_raw"]][0],
            "pn_std": ln["pn_std"], "pn_raw": ln["pn_raw"],
            "description": ln["description"],
            "qty": ln["qty"], "return_qty": ln["return_qty"],
            "serial_numbers": ln["serial_numbers"],
            "anomaly_flags": ln["anomaly_flags"], "import_batch_id": batch_id,
            "adjust_warehouse_raw": ln.get("adjust_warehouse_raw"),
            **{f: ln.get(f) for f in mapping.MAINTENANCE_LINE_DISPLAY_FIELDS},
        } for ln in result.lines if ln.get("_order_raw_id") in wanted]

    def _merge_order_stats(stats: dict) -> None:
        for pn in stats.pop("_touched_parts", ()):
            counted_parts.add(pn)
        for key in ("inserted", "updated", "skipped"):
            order_stats[key] += stats[key]
        order_stats["changed_keys"].update(stats["changed_keys"])

    def _merge_line_stats(stats: dict) -> None:
        for key in ("inserted", "updated", "skipped", "semantic_updated",
                    "unchanged", "protected", "legacy_review"):
            if isinstance(stats.get(key), int):
                line_stats[key] += stats[key]
        line_stats["changed_keys"].update(stats.get("changed_keys") or set())
        counts = stats.get("protected_field_counts")
        if isinstance(counts, dict):
            if line_stats["protected_field_counts"] is None:
                line_stats["protected_field_counts"] = {}
            for field, count in counts.items():
                line_stats["protected_field_counts"][field] = (
                    line_stats["protected_field_counts"].get(field, 0) + count
                )

    def _write_order_group(rows: list[dict], *, update_cols: list[str] | None) -> list[dict]:
        raw_ids = [row["raw_order_id"] for row in rows]
        source_lines = [
            ln for ln in result.lines if ln.get("_order_raw_id") in set(raw_ids)
        ]
        # 前置维度与事实行同一保存点：客户/商品/别名失败只回滚这批行。
        resolution, _created = _resolve_line_parts(session, source_lines, is_sales=False)
        _upsert_aliases(session, source_lines, resolution)
        cust_rows = []
        seen_names: set[str] = set()
        for raw_id in raw_ids:
            name = customer_by_order.get(raw_id)
            if name and name not in seen_names:
                seen_names.add(name)
                cust_rows.append({
                    "name_raw": name, "name_normalized": name,
                    "customer_type": None, "customer_source": None, "city": None,
                })
        cust_id = _upsert_named_dim(
            session, DimCustomer, cust_rows,
            ["name_normalized", "customer_type", "customer_source", "city"],
        )
        for row in rows:
            name = customer_by_order.get(row["raw_order_id"])
            row["customer_id"] = cust_id.get(name) if name else None
        planned = [remount_by_id[row["raw_order_id"]] for row in rows
                   if row["raw_order_id"] in remount_by_id]
        if planned or (update_cols and "order_no" in update_cols):
            from app.services.maintenance_issue_order_links import flag_legacy_issue_orders

            flag_legacy_issue_orders(
                session, incoming={row["raw_order_id"]: row["order_no"] for row in rows},
                remounted=remount_by_id, locked_projects=prelocked_states,
                operated_by=_import_operator(operated_by), batch_id=batch_id,
            )
        for remount in planned:
            _deactivate_planned_assignment(
                session, remount, batch_id=batch_id, operated_by=operated_by,
            )
        stats = _upsert_facts(
            session, FMaintenanceOrder, rows, FMaintenanceOrder.raw_order_id,
            update_cols, audit=audit, track_changed=True,
        )
        stats = dict(stats)
        stats["_touched_parts"] = sorted({
            ln.get("pn_std") for ln in source_lines if ln.get("pn_std")
        })
        if planned:
            _attach_remounted_orders(
                session, [_public_remount(row) for row in planned],
                batch_id=batch_id, operated_by=operated_by,
            )
        raw_ids = [row["raw_order_id"] for row in rows]
        oid_map = dict(session.execute(
            select(FMaintenanceOrder.raw_order_id, FMaintenanceOrder.id)
            .where(FMaintenanceOrder.raw_order_id.in_(raw_ids))
        ).all()) if raw_ids else {}
        group_lines = _line_rows_for(raw_ids, oid_map, resolution)
        group_line_stats = _upsert_maintenance_lines(
            session, group_lines, FMaintenanceLine.raw_line_id,
            line_update_cols if upsert else None, audit=audit,
            batch_id=batch_id, operated_by=operated_by,
        )
        return [_public_remount(row) for row in planned], stats, group_line_stats

    # 非 23514 的写入错误（含客户/商品/别名）只回滚这一张需求单。
    # 23514 继续向外抛，走整文件中文拒绝。跳过模式同样把维度写进保存点。
    for write_address in (True, False):
        rows = [row for row in order_rows
                if (row["raw_order_id"] in address_write_ids) == write_address]
        base_cols = (_MAINT_ORDER_UPD if write_address else
                     [c for c in _MAINT_ORDER_UPD if c != "receiver_address"])
        masked_cols = _mask_maintenance_update_cols(
            base_cols, present_head, _MAINT_ORDER_SOURCE_DEPS,
            _MAINT_ORDER_ALWAYS_UPD,
            keep=("receiver_address",) if write_address else (),
        )
        update_cols = masked_cols if upsert else None

        def _group(chunk: list[dict], cols: list[str] | None = update_cols):
            return _write_order_group(chunk, update_cols=cols)

        applied, failed, order_part, line_part = _isolated_maintenance_upsert(
            session, rows, write_group=_group,
        )
        for part in _iter_stats(order_part):
            _merge_order_stats(part)
        for part in _iter_stats(line_part):
            _merge_line_stats(part)
        successful_remounts.extend(applied)
        if failed:
            blocked_orders.update(failed)
            row_write_failures += _append_row_write_errors(result, failed)
    remounts = successful_remounts
    new_parts = len(counted_parts)

    # 5) 工作簿 revision 失效：写后复核（probe 外项目 → fail closed 整批回滚），
    #    再让「头或行确有业务字段变化」的单据归属项目各 bump 一次。
    current_line_order_raw = dict(session.execute(
        select(FMaintenanceLine.raw_line_id, FMaintenanceOrder.raw_order_id)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .where(FMaintenanceLine.raw_line_id.in_(incoming_line_raw_ids))
    ).all()) if incoming_line_raw_ids else {}
    changed_orders = set(order_stats["changed_keys"])
    for raw_line_id in line_stats["changed_keys"]:
        if current := current_line_order_raw.get(raw_line_id):
            changed_orders.add(current)
        if previous := previous_line_order_raw.get(raw_line_id):
            changed_orders.add(previous)
    bumped_projects = _bump_workbooks_for_changed_orders(
        session,
        prelocked=prelocked_states,
        source_order_ids=source_order_ids,
        changed_source_order_ids=changed_orders,
    )
    for project_id in sorted(
        {row["old_project_id"] for row in remounts} - set(bumped_projects)
    ):
        state = prelocked_states.get(project_id)
        if state is None:
            continue
        _project_ops.bump_locked_workbook_revision(session, state=state)
        bumped_projects.append(project_id)

    return {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": line_stats["inserted"],
        "fact_rows_updated": line_stats["updated"],
        "fact_rows_skipped": line_stats["skipped"],
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "orders_inserted": order_stats["inserted"],
        "orders_updated": order_stats["updated"],
        "import_mode": mode,
        "new_parts": new_parts,
        # 新反馈不改变 fact_rows_updated 的旧同键匹配口径。
        "orders_semantic_updated": len(order_stats["changed_keys"]),
        "fact_rows_semantic_updated": line_stats["semantic_updated"],
        "fact_rows_unchanged": line_stats["unchanged"],
        "fact_rows_protected": line_stats["protected"],
        "protected_field_counts": line_stats["protected_field_counts"],
        "fact_rows_legacy_review": line_stats["legacy_review"],
        # plan v1.3 M1-2/M1-3：无明细单头保留计数（样例 ≤50）与展示列坏值计数
        "headless_orders": len(result.headless_order_ids),
        "headless_order_ids_sample": result.headless_order_ids[:50],
        "rows_display_issue": result.rows_display_issue,
        # K3：本次语义写入导致 workbook revision 失效的项目数（仅归属项目各一次）
        "workbook_projects_bumped": len(bumped_projects),
        # D-0054：改挂回执与无法唯一归属的行数。空结果也返回，供调用方省略对外字段。
        "xsdd_reassignments": remounts,
        "xsdd_project_conflicts": xsdd_conflict_rows,
        "xsdd_blocked_order_ids": sorted(blocked_orders),
        "row_write_failures": row_write_failures,
    }


# 可更新字段（upsert 修复模式）：排除幂等主键 raw_line_id
_EXPENSE_UPD = ["bxd_no", "line_no", "data_status", "expense_date", "person",
                "expense_type", "fee_category", "reason", "linked_sales_order_no",
                "amount", "amount_ex_tax", "amount_inc_tax", "tax_basis",
                "tax_rate_used", "import_batch_id"]


def _invalidate_expense_snapshot_state(
    session: Session,
    *,
    contracts: set[str],
    batch_id: int,
    operated_by: str | None,
) -> None:
    """普通报销导入改变事实后，使旧“费用全量快照”声明立即失效。"""
    if not contracts:
        return
    rows = [
        {
            "contract_no": contract,
            "revision": 1,
            "expense_snapshot_complete": False,
            "last_import_batch_id": batch_id,
            "updated_by": operated_by,
        }
        for contract in sorted(contracts)
    ]
    stmt = pg_insert(MaintenanceContractWorkbookState).values(rows)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                MaintenanceContractWorkbookState.contract_no,
            ],
            set_={
                "revision":
                    MaintenanceContractWorkbookState.revision + 1,
                "expense_snapshot_complete": False,
                "last_import_batch_id": batch_id,
                "updated_by": operated_by,
                "updated_at": func.now(),
            },
        ),
    )


def _void_raw_expense_row(session: Session, row, *, batch_id: int, operated_by: str | None,
                          table: str, changed_raw_ids: set, extra_after: dict | None = None) -> bool:
    """把一条事实行软作废并写审计（无条件写，不受 audit_overwrites 开关影响——这是
    身份层面的改动，必须留痕）。已作废的不重复处理。返回是否真的改了。"""
    if row is None or row.data_status in expense_void.VOID_STATUSES:
        return False
    before = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
    before["raw_line_id"] = row.raw_line_id
    row.data_status = "已作废"
    row.import_batch_id = batch_id
    after = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
    after["raw_line_id"] = row.raw_line_id
    after.update(extra_after or {})
    _audit_overwrites(session, "import_overwrite", table, [(row.id, before, after)],
                      operated_by, batch_id)
    changed_raw_ids.add(row.raw_line_id)
    return True


# 足以从审计本身重建被删归因（含全部 NOT NULL 列）
_ATTR_AUDIT_FIELDS = (
    "expense_id", "project_id", "project_contract_id", "raw_expense_line_id", "expense_ref",
    "expense_date", "applicant", "category", "expense_reason", "tax_basis", "amount_ex_tax",
    "amount_inc_tax", "tax_rate_used", "raw_status", "status_mapping_state",
    "normalized_status", "status_mapping_version", "ownership_mapping_state", "version",
)
_TAKEOVER_DIFF_FIELDS = ("amount_ex_tax", "amount_inc_tax", "expense_date", "fee_category",
                         "linked_sales_order_no", "person", "reason")


def _retire_legacy_expense_identity(session: Session, *, duplicate_attr, legacy_raw,
                                    successor, batch_id: int, operated_by: str | None,
                                    changed_raw_ids: set) -> tuple[str | None, bool, bool]:
    """键形态升级接管：旧归因让位（删除 + 项目事实审计），旧键事实行作废（导入覆盖审计）。

    调用方已按协议顺序持有归因行锁与旧键事实行锁。之后调用方照常 sync_attribution_from_raw
    为原生键建新归因。删除而不是置 void：uq_maintenance_project_expense_ref(project_id,
    expense_ref) 要求业务身份唯一，一条 void 的旧归因留着仍与新归因同 ref 撞在一起。

    审计记录接管前后的金额/日期/类别/合同/人员/事由差异：不设金额门槛（源端更正金额是
    合法场景，等额重排又能绕过门槛），但差异必须可事后复核。
    返回（旧键行合同串, 金额是否变化, 本次是否真的把旧键行置为作废）。
    """
    from app.services.maintenance_expense_integrity import expense_id_for

    before = {c: _jsonable(getattr(duplicate_attr, c)) for c in _ATTR_AUDIT_FIELDS}
    diff = {}
    if legacy_raw is not None:
        for c in _TAKEOVER_DIFF_FIELDS:
            old_v, new_v = getattr(legacy_raw, c, None), getattr(successor, c, None)
            if _jsonable(old_v) != _jsonable(new_v):
                diff[c] = {"legacy": _jsonable(old_v), "successor": _jsonable(new_v)}
    after = {"superseded_by": expense_id_for(successor.raw_line_id),
             "successor_raw_line_id": successor.raw_line_id, "diff": diff}
    _project_ops._fact_audit(
        session, project_id=duplicate_attr.project_id, entity_type="expense",
        entity_id=duplicate_attr.expense_id, action="supersede", before=before, after=after,
        reason=f"键形态升级接管·旧归因让位（batch {batch_id}）", operated_by=operated_by or "system",
    )
    session.delete(duplicate_attr)
    session.flush()               # 归因 DELETE 先落库，再动事实行（锁序协议）
    voided_here = _void_raw_expense_row(
        session, legacy_raw, batch_id=batch_id, operated_by=operated_by,
        table="f_project_expense(键形态升级接管·旧键行作废)", changed_raw_ids=changed_raw_ids,
        extra_after={"superseded_by": expense_id_for(successor.raw_line_id)},
    )
    session.flush()
    amount_changed = "amount_ex_tax" in diff or "amount_inc_tax" in diff
    return ((legacy_raw.linked_sales_order_no if legacy_raw is not None else None),
            amount_changed, voided_here)


def _load_expense(session: Session, result: TransformResult, batch_id: int,
                  mode: str = "skip", operated_by: str | None = None,
                  audit_overwrites: bool = False, expected_void_fingerprint: str | None = None) -> dict:
    """报销明细入库：单表平铺，按 raw_line_id 幂等（§16.3/§17.4）。

    不建商品/客户维度（费用行无 PN）。项目归集以“发生日命中的唯一历史合同”为
    权威；没有正式合同证据时只允许沿稳定 WBDD 挂靠留下 unmapped 待治理事实，绝不
    猜合同。skip=增量；upsert=本文件覆盖所含 XSDD：文件里消失的旧行软作废，保留
    raw/FK/审计链，不再物理删除。

    raw、canonical attribution、项目工作簿 revision 在同一事务完成；因此导入成功
    后卡片/工作区下一次请求立即读取新成本，任一步失败则整批回滚。
    """
    from app.models.maintenance_project import (
        MaintenanceProject,
        MaintenanceProjectContract,
    )
    from app.models.maintenance_project_operations import (
        MaintenanceProjectExpenseAttribution,
    )
    from app.services.maintenance_expense_integrity import (
        ExpenseIntegrityError,
        OwnershipConflictError,
        KEY_FAMILY_COMPOSITE,
        KEY_FAMILY_CONTENT,
        KEY_FAMILY_NATIVE,
        content_key_digest,
        duplicate_identity_verdict,
        expense_id_for,
        expense_ref_for,
        find_ownership_candidates,
        normalize_contract_no,
        raw_backed_key,
        raw_key_family,
        sync_attribution_from_raw,
    )

    upsert = (mode == "upsert")
    audit = (operated_by, batch_id) if (upsert and audit_overwrites) else None
    incoming_by_id = {
        str(line["raw_line_id"]): line
        for line in result.lines
        if line.get("raw_line_id")
    }
    # 删除侧的输入与判定只认 expense_void：预演与执行共用同一份规则，不存在第二份实现
    void_inputs = expense_void.plan_inputs(result, mode=mode)
    contracts = set(void_inputs.contracts)
    incoming_ids = sorted(incoming_by_id)
    existing_scope: dict[str, FProjectExpense] = {}
    if incoming_ids:
        existing_scope.update({
            row.raw_line_id: row
            for row in session.scalars(
                select(FProjectExpense).where(
                    FProjectExpense.raw_line_id.in_(incoming_ids)
                )
            )
        })
    scope_contracts = expense_void.scope_contracts(void_inputs)
    if scope_contracts:
        existing_scope.update({
            row.raw_line_id: row
            for row in session.scalars(
                select(FProjectExpense).where(
                    FProjectExpense.linked_sales_order_no.in_(scope_contracts)
                )
            )
        })
    affected_ids = sorted(set(incoming_ids) | set(existing_scope))
    # 预演承诺·第一次复核（无锁探针，便宜地中止）：作废候选集在这里就由 affected_ids
    # 定死，之后还有逐行锁与归属探测（客户形态实测约 45s、全程持全局导入锁），不该
    # 等到那之后才发现预演已失效。expected 为 None（直接调用 run_import）则不检查。
    if expected_void_fingerprint is not None:
        expense_void.assert_fingerprint(
            expense_void.classify(existing_scope, void_inputs), void_inputs,
            existing_scope, expected_void_fingerprint)
    affected_expense_ids = [expense_id_for(raw_id) for raw_id in affected_ids]
    existing_attributions = list(session.scalars(
        select(MaintenanceProjectExpenseAttribution).where(
            or_(
                MaintenanceProjectExpenseAttribution.raw_expense_line_id.in_(affected_ids),
                MaintenanceProjectExpenseAttribution.expense_id.in_(affected_expense_ids),
            )
        )
    )) if affected_ids else []
    existing_attr_by_raw = {
        (row.raw_expense_line_id or row.expense_id.removeprefix("bxd:")): row
        for row in existing_attributions
    }

    # WBDD fallback is project evidence only, never a contract mapping.  Build it
    # once using the same normalized XSDD identity as historical contract lookup.
    fallback_projects: dict[str, set[str]] = {}
    for linked_no, project_id in session.execute(
        select(
            FMaintenanceOrder.linked_sales_order_no,
            MaintenanceSourceOrderAssignment.project_id,
        )
        .join(
            MaintenanceSourceOrderAssignment,
            MaintenanceSourceOrderAssignment.source_order_id
            == FMaintenanceOrder.raw_order_id,
        )
        .where(
            MaintenanceSourceOrderAssignment.is_active.is_(True),
            FMaintenanceOrder.linked_sales_order_no.is_not(None),
        )
    ):
        key = normalize_contract_no(linked_no)
        if key:
            fallback_projects.setdefault(key, set()).add(project_id)

    def _candidate_project_ids(linked_no, expense_date) -> set[str]:
        if not linked_no or expense_date is None:
            return set()
        candidates = find_ownership_candidates(
            session,
            linked_sales_order_no=linked_no,
            expense_date=expense_date,
        )
        if candidates:
            return {candidate.project_id for candidate in candidates}
        return set(fallback_projects.get(normalize_contract_no(linked_no), ()))

    # Probe every possible old/new owner before facts.  Later revalidation rejects
    # a project that appeared outside this envelope instead of taking a late state
    # lock (which would invert the global state→project→contract→attribution→raw order).
    lock_project_ids = {row.project_id for row in existing_attributions}
    for raw_id in affected_ids:
        incoming = incoming_by_id.get(raw_id)
        existing = existing_scope.get(raw_id)
        linked_no = (
            incoming.get("linked_sales_order_no")
            if incoming is not None
            else existing.linked_sales_order_no if existing is not None else None
        )
        expense_date = (
            incoming.get("expense_date")
            if incoming is not None
            else existing.expense_date if existing is not None else None
        )
        lock_project_ids.update(_candidate_project_ids(linked_no, expense_date))
    states = _project_ops.lock_workbook_states(
        session, project_ids=lock_project_ids
    )
    for project_id in sorted(lock_project_ids):
        project = session.scalar(
            select(MaintenanceProject)
            .where(MaintenanceProject.project_id == project_id)
            .with_for_update()
        )
        if project is None:
            raise WorkbookInvalidationConflictError(
                "报销导入期间项目已不存在，整批未写入，请重试"
            )
    if lock_project_ids:
        list(session.scalars(
            select(MaintenanceProjectContract)
            .where(MaintenanceProjectContract.project_id.in_(sorted(lock_project_ids)))
            .order_by(MaintenanceProjectContract.project_contract_id)
            .with_for_update()
        ))
    for raw_id in affected_ids:
        session.execute(select(func.pg_advisory_xact_lock(
            func.hashtextextended(f"maintenance-expense-row:{raw_id}", 0)
        )))
    if affected_expense_ids:
        list(session.scalars(
            select(MaintenanceProjectExpenseAttribution)
            .where(MaintenanceProjectExpenseAttribution.expense_id.in_(affected_expense_ids))
            .order_by(MaintenanceProjectExpenseAttribution.expense_id)
            .with_for_update()
            # These entities were loaded during the pre-lock ownership probe.
            # A concurrent ledger apply may have committed while we waited for
            # state/advisory locks; overwrite the identity-map snapshot with the
            # row version that is actually locked.
            .execution_options(populate_existing=True)
        ))
    if affected_ids:
        list(session.scalars(
            select(FProjectExpense)
            .where(FProjectExpense.raw_line_id.in_(affected_ids))
            .order_by(FProjectExpense.raw_line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ))

    # Re-read after locks: an unlocked probe is never mutation authority.
    locked_existing = {
        row.raw_line_id: row
        for row in session.scalars(
            select(FProjectExpense).where(
                FProjectExpense.raw_line_id.in_(affected_ids)
            )
            .execution_options(populate_existing=True)
        )
    } if affected_ids else {}
    # 加锁重读之后、任何写入之前做判定；两道抑制（有行被排除 / 触及多合同）
    # 都在 expense_void.classify 里，这里只执行它给出的 void_ids。
    decision = expense_void.classify(locked_existing, void_inputs)
    # 预演承诺·第二次复核（加锁重读后，权威）：与令牌指纹不符 ⇒ 任何写入之前整批中止。
    expense_void.assert_fingerprint(decision, void_inputs, locked_existing,
                                    expected_void_fingerprint)
    void_fingerprint = expense_void.fingerprint(decision, void_inputs, locked_existing)
    replaced = len(locked_existing) if upsert else 0
    voided = 0
    void_protected = len(decision.protected_ids)   # 抑制形态下的 COUNT 在归因循环之后算（要排除身份接管作废的行）
    changed_raw_ids: set[str] = set()
    void_audits: list[tuple] = []
    for raw_id in decision.void_ids:
        row = locked_existing[raw_id]
        before = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
        row.data_status = "已作废"
        row.import_batch_id = batch_id
        changed_raw_ids.add(raw_id)
        voided += 1
        if audit:
            after = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
            void_audits.append((row.id, before, after))
    if audit and void_audits:
        _audit_overwrites(
            session,
            "import_overwrite",
            "f_project_expense(缺行作废)",
            void_audits,
            operated_by,
            batch_id,
        )
    rows = [{**ln, "import_batch_id": batch_id} for ln in result.lines]
    stats = _upsert_facts(session, FProjectExpense, rows, FProjectExpense.raw_line_id,
                          _EXPENSE_UPD if upsert else None, audit=audit,
                          track_changed=True)
    changed_raw_ids.update(stats["changed_keys"])

    session.flush()
    current_raw_by_id = {
        row.raw_line_id: row
        for row in session.scalars(
            select(FProjectExpense)
            .where(FProjectExpense.raw_line_id.in_(affected_ids))
            .order_by(FProjectExpense.raw_line_id)
            # _upsert_facts uses PostgreSQL Core INSERT .. ON CONFLICT and does
            # not synchronize ORM instances already present in the Session.
            # Without populate_existing, attribution sync mirrors the pre-upsert
            # amount/status and cards stay stale until a later import.
            .execution_options(populate_existing=True)
        )
    } if affected_ids else {}
    changed_project_ids: set[str] = set()
    attribution_counts: dict[str, dict[str, int]] = {}
    attributions_synced = 0
    attribution_duplicates_skipped = 0
    attribution_unowned_skipped = 0
    attribution_legacy_takeovers = 0
    attribution_legacy_skipped = 0
    attribution_legacy_unresolved = 0
    attribution_legacy_orphans_voided = 0
    takeovers_amount_changed = 0
    legacy_siblings_active = 0
    identity_voided_raw_ids: set[str] = set()   # 本批因键形态接管/跳过而作废的事实行
    identity_contracts: set[str] = set()        # 它们所属的合同串（字面不同也要失效快照）
    retired_raw_ids: set[str] = set()           # 已让位的旧键：循环再遇到直接跳过，不重复计数
    for raw_id in affected_ids:
        if raw_id in retired_raw_ids:
            continue
        raw = current_raw_by_id.get(raw_id)
        if raw is None:
            raise WorkbookInvalidationConflictError(
                "报销导入行在应用期间消失，整批未写入，请重试"
            )
        candidates = (
            find_ownership_candidates(
                session,
                linked_sales_order_no=raw.linked_sales_order_no,
                expense_date=raw.expense_date,
            )
            if raw.expense_date is not None else ()
        )
        candidate_projects = {candidate.project_id for candidate in candidates}
        current_attr = session.get(
            MaintenanceProjectExpenseAttribution, expense_id_for(raw_id)
        )
        target_project_id: str | None = None
        if len(candidate_projects) == 1:
            target_project_id = next(iter(candidate_projects))
        elif current_attr is not None:
            target_project_id = current_attr.project_id
        else:
            fallback = fallback_projects.get(
                normalize_contract_no(raw.linked_sales_order_no), set()
            )
            if len(fallback) == 1:
                target_project_id = next(iter(fallback))
        if target_project_id is None:
            attribution_unowned_skipped += 1
            continue
        if target_project_id not in states:
            raise WorkbookInvalidationConflictError(
                "报销导入期间出现预锁集合外的项目归属，整批未写入，请重试"
            )
        # 锁序协议：先归因行，再事实行（与费用归集工作簿 apply 同序；autoflush=False
        # 下 delete 只是 pending，必须显式 flush 后才去锁事实行，否则实际落库顺序反过来
        # 与并发写者成环——对抗核验实跑出 DeadlockDetected）。
        duplicate_attr = session.scalar(
            select(MaintenanceProjectExpenseAttribution).where(
                MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                MaintenanceProjectExpenseAttribution.expense_ref == expense_ref_for(raw),
                MaintenanceProjectExpenseAttribution.expense_id
                != expense_id_for(raw_id),
            ).with_for_update()
        )
        if duplicate_attr is None and raw_key_family(raw_id) == KEY_FAMILY_NATIVE \
                and raw.expense_date is not None:
            # 旧视图既无数据ID也无序号时落成 EXP: 内容键：有单号则 expense_ref 只有单号，
            # 连单号都没有则 expense_ref 就是 EXP 键本身——两种都与带序号原生行的 ref 永不
            # 相等，不处理就是静默双计。按**内容摘要**直接找旧归因（不依赖任一侧有无单号，
            # Codex P1）：找到即逐字节同内容，接管；同单号却对不上摘要的，上报 unresolved，
            # 绝不猜。
            digest = content_key_digest(
                xsdd=raw.linked_sales_order_no, expense_date=raw.expense_date,
                amount=raw.amount, reason=raw.reason, person=raw.person)
            by_content = session.scalar(
                select(MaintenanceProjectExpenseAttribution).where(
                    MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                    MaintenanceProjectExpenseAttribution.expense_id != expense_id_for(raw_id),
                    or_(
                        MaintenanceProjectExpenseAttribution.raw_expense_line_id.like(f"EXP:{digest}#%"),
                        MaintenanceProjectExpenseAttribution.expense_id.like(f"bxd:EXP:{digest}#%"),
                    ),
                ).with_for_update()
            )
            if by_content is not None:
                duplicate_attr = by_content
            elif raw.bxd_no and raw.line_no is not None:
                seqless = session.scalar(
                    select(MaintenanceProjectExpenseAttribution).where(
                        MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                        MaintenanceProjectExpenseAttribution.expense_ref == raw.bxd_no,
                        MaintenanceProjectExpenseAttribution.expense_id != expense_id_for(raw_id),
                    )
                )
                key = raw_backed_key(seqless) if seqless is not None else None
                if key and raw_key_family(key) == KEY_FAMILY_CONTENT:
                    attribution_legacy_unresolved += 1
                    _log.warning(
                        "expense identity unresolved: batch=%s project=%s bxd=%s "
                        "seqless_legacy=%s native=%s (content digest mismatch)",
                        batch_id, target_project_id, raw.bxd_no, key, raw_id,
                    )
        if duplicate_attr is None and raw_key_family(raw_id) == KEY_FAMILY_NATIVE \
                and raw.data_status not in expense_void.VOID_STATUSES:
            # 孤儿旧键行：与本原生行同一业务身份（同合同域 + 同 单号#序号，或同内容摘要），
            # 但从未建成归因——接管碰不到它（没有旧归因可让位），它却仍生效：预算看板按事
            # 实行汇总会双计，合同重算守卫会把它当真重复（2026-09-05 验收③）。一并带审计作废。
            orphan_filters = [
                FProjectExpense.raw_line_id != raw_id,
                or_(FProjectExpense.data_status.is_(None),
                    FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
            ]
            identity_filter = None
            if raw.bxd_no and raw.line_no is not None:
                identity_filter = and_(FProjectExpense.bxd_no == raw.bxd_no,
                                       FProjectExpense.line_no == raw.line_no)
            if raw.expense_date is not None:
                digest_like = FProjectExpense.raw_line_id.like(
                    f"EXP:{content_key_digest(xsdd=raw.linked_sales_order_no, expense_date=raw.expense_date, amount=raw.amount, reason=raw.reason, person=raw.person)}#%")
                identity_filter = digest_like if identity_filter is None else or_(identity_filter, digest_like)
            if identity_filter is not None:
                for orphan in session.scalars(
                    select(FProjectExpense).where(*orphan_filters, identity_filter).with_for_update()
                ).all():
                    if raw_key_family(orphan.raw_line_id) == KEY_FAMILY_NATIVE:
                        continue                                   # 同形态不同键＝真重复，留给归因守卫
                    if normalize_contract_no(orphan.linked_sales_order_no) != normalize_contract_no(
                            raw.linked_sales_order_no):
                        continue                                   # 跨合同域不是同一笔账
                    if session.get(MaintenanceProjectExpenseAttribution,
                                   expense_id_for(orphan.raw_line_id)) is not None:
                        continue                                   # 有归因的走下面的接管路径
                    if _void_raw_expense_row(
                        session, orphan, batch_id=batch_id, operated_by=operated_by,
                        table="f_project_expense(键形态孤儿作废·原生键为准)",
                        changed_raw_ids=changed_raw_ids,
                        extra_after={"superseded_by": expense_id_for(raw_id)},
                    ):
                        attribution_legacy_orphans_voided += 1
                        identity_voided_raw_ids.add(orphan.raw_line_id)
                        retired_raw_ids.add(orphan.raw_line_id)
                        if orphan.linked_sales_order_no:
                            identity_contracts.add(orphan.linked_sales_order_no)
                        _log.info(
                            "expense identity orphan voided: batch=%s project=%s ref=%s orphan=%s native=%s",
                            batch_id, target_project_id, expense_ref_for(raw), orphan.raw_line_id, raw_id,
                        )
        if duplicate_attr is not None:
            existing_key = raw_backed_key(duplicate_attr)
            counterpart = session.scalar(
                select(FProjectExpense)
                .where(FProjectExpense.raw_line_id == existing_key)
                .with_for_update()
            ) if existing_key else None
            verdict = duplicate_identity_verdict(existing_key, raw_id) if existing_key else "conflict"
            same_contract = (
                counterpart is not None
                and normalize_contract_no(counterpart.linked_sales_order_no)
                == normalize_contract_no(raw.linked_sales_order_no)
            )
            reject_reason = None
            if existing_key is None:
                reject_reason = "既有归因是手工独立归因，不参与键形态判定"
            elif not same_contract:
                # 复合键的 @合同域hash 正是为了让跨合同同名单号不互撞；接管只在同合同域内
                reject_reason = "两把键分属不同合同域"
            elif verdict == "keep_native" and not (
                duplicate_attr.normalized_status == "approved"
                and counterpart.data_status not in expense_void.VOID_STATUSES
                and existing_key not in decision.void_ids
            ):
                # 原生侧已作废/正被本批缺行作废：再把来行作废就是两把键都没了、整条
                # 业务行从所有读模型消失且回执不报错。退回整批拒绝（与改动前一致）。
                reject_reason = "原生键行已作废或正被本批作废，来行为遗留形态"
            if reject_reason is None and verdict == "takeover":
                legacy_contract, amount_changed, voided_here = _retire_legacy_expense_identity(
                    session, duplicate_attr=duplicate_attr, legacy_raw=counterpart,
                    successor=raw, batch_id=batch_id, operated_by=operated_by,
                    changed_raw_ids=changed_raw_ids,
                )
                attribution_legacy_takeovers += 1
                takeovers_amount_changed += int(amount_changed)
                retired_raw_ids.add(existing_key)
                if voided_here:
                    # 锚定修复模式下旧键行不在 incoming，缺行作废循环已先把它作废并计入
                    # expense_rows_voided——同一物理行不能再进 voided_by_identity（Codex P2）
                    identity_voided_raw_ids.add(existing_key)
                if legacy_contract:
                    identity_contracts.add(legacy_contract)
                if raw_key_family(existing_key) == KEY_FAMILY_COMPOSITE:
                    # 同一报销单在旧键域下仍生效、且不在本表的其它明细行：本表可能只覆盖了
                    # 该单的一部分（序号重排 + 部分导出），接管后会多计——回执提示核对
                    scope = existing_key.rsplit("@", 1)[-1]
                    legacy_siblings_active += session.scalar(
                        select(func.count()).select_from(FProjectExpense).where(
                            FProjectExpense.bxd_no == counterpart.bxd_no,
                            FProjectExpense.raw_line_id.like(f"%@{scope}"),
                            FProjectExpense.raw_line_id != existing_key,
                            or_(FProjectExpense.data_status.is_(None),
                                FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
                            FProjectExpense.raw_line_id.not_in(incoming_ids) if incoming_ids else true(),
                        )
                    ) or 0
                _log.info(
                    "expense identity takeover: batch=%s project=%s ref=%s legacy=%s native=%s",
                    batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id,
                )
            elif reject_reason is None and verdict == "keep_native":
                if _void_raw_expense_row(
                    session, raw, batch_id=batch_id, operated_by=operated_by,
                    table="f_project_expense(键形态降级跳过·遗留键行作废)",
                    changed_raw_ids=changed_raw_ids,
                    extra_after={"superseded_by": expense_id_for(existing_key)},
                ):
                    attribution_legacy_skipped += 1
                    identity_voided_raw_ids.add(raw_id)
                    if raw.linked_sales_order_no:
                        identity_contracts.add(raw.linked_sales_order_no)
                    _log.info(
                        "expense identity legacy skipped: batch=%s project=%s ref=%s native=%s legacy=%s",
                        batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id,
                    )
                continue
            else:
                # 同形态不同键＝真重复（如报销单退回重提换了数据ID），或上面判定不满足
                # 接管前提。绝不让旧归因在业务身份撞车后继续计数：整批受控拒绝。
                attribution_duplicates_skipped += 1
                why = reject_reason or "同形态不同键，属真重复"
                _log.warning(
                    "expense import duplicate identity: batch=%s project=%s ref=%s "
                    "existing=%s incoming=%s reason=%s",
                    batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id, why,
                )
                raise ImportIntegrityError(
                    "报销导入出现同项目重复费用单号与序号，整批未写入，请先治理重复行"
                    f"（{expense_ref_for(raw)}，项目 {target_project_id}：{why}；"
                    f"既有键 {existing_key or duplicate_attr.expense_id} / 本次键 {raw_id}）"
                )
        try:
            sync_result = sync_attribution_from_raw(
                session,
                raw=raw,
                project_id=target_project_id,
                status_mapping_version="expense-import-v2",
            )
        except OwnershipConflictError as exc:
            _log.warning(
                "expense import ownership conflict: batch=%s project=%s raw=%s: %s",
                batch_id, target_project_id, raw_id, exc,
            )
            raise ImportIntegrityError(
                "报销历史合同与项目归属冲突，整批未写入，请先治理合同归属"
            ) from exc
        except ExpenseIntegrityError as exc:
            # Once a project owner is known, omitting its canonical row would hide
            # a real completeness gap; for existing rows it would additionally
            # preserve a stale mapped+approved amount.  Keep raw, attribution and
            # workbook revision atomic by rejecting the whole batch.
            _log.warning(
                "expense import row not projectable: batch=%s project=%s raw=%s: %s",
                batch_id, target_project_id, raw_id, exc,
            )
            raise ImportIntegrityError(
                "报销导入行缺少日期或完整税额，无法安全刷新项目归因，整批未写入"
            ) from exc
        if not sync_result.changed:
            continue
        attributions_synced += 1
        changed_project_ids.update(sync_result.affected_project_ids)
        for project_id in sync_result.affected_project_ids:
            bucket = attribution_counts.setdefault(
                project_id, {"created": 0, "updated": 0}
            )
            bucket["created" if sync_result.created else "updated"] += 1
    for project_id in sorted(changed_project_ids):
        _project_ops._fact_audit(
            session,
            project_id=project_id,
            entity_type="expense",
            entity_id=f"import:{batch_id}",
            action="bulk_sync",
            before=None,
            after=attribution_counts.get(project_id, {}),
            reason=f"报销导入同步项目归因（batch {batch_id}）",
            operated_by=operated_by or "system",
        )
        _project_ops.bump_locked_workbook_revision(
            session, state=states[project_id]
        )

    if decision.suppressed_reason and contracts:
        # 抑制时不按合同扩宽 scope（不锁、不同步那些旧行），被保留的行数单独 COUNT：
        # 回执必须说清「本该作废多少行没作废」。与 expense_void.classify 同口径：NULL
        # 状态也是作废候选（三值逻辑下裸 NOT IN 会把 NULL 排除，Codex P2）。本批因键形态
        # 接管而作废的行不算「被保留」——它们单列在 expense_rows_voided_by_identity。
        excluded = sorted(set(incoming_ids) | identity_voided_raw_ids)
        void_protected = session.scalar(
            select(func.count()).select_from(FProjectExpense).where(
                FProjectExpense.linked_sales_order_no.in_(sorted(contracts)),
                or_(FProjectExpense.data_status.is_(None),
                    FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
                FProjectExpense.raw_line_id.not_in(excluded) if excluded else true(),
            )
        ) or 0

    previous_contracts = {
        row.linked_sales_order_no
        for row in existing_scope.values()
        if row.linked_sales_order_no
    }
    changed_contracts = set(contracts) | previous_contracts | identity_contracts
    if changed_contracts and (
        changed_raw_ids or voided or identity_voided_raw_ids
    ):
        _invalidate_expense_snapshot_state(
            session,
            contracts=changed_contracts,
            batch_id=batch_id,
            operated_by=operated_by,
        )
    return {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": stats["inserted"],
        "fact_rows_updated": stats["updated"],
        "fact_rows_skipped": stats["skipped"],
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "expense_rows_replaced": replaced,
        "expense_rows_voided": voided,
        # 「本该作废、但因抑制而保留」的旧行数。>0 ⇒ 删除侧未生效——回执必须显示，
        # 否则用户会以为「以本表为准」已完全生效（作废是减钱动作，留旧账比丢账安全，
        # 但不能不说）。原因见 expense_void_suppressed_reason。
        "expense_rows_void_protected": void_protected,
        "expense_void_suppressed_reason": decision.suppressed_reason,
        # 本批实际执行的作废集合摘要（与预演令牌里的指纹同一算法），回执可对账。
        "expense_void_fingerprint": void_fingerprint,
        # 被排除的无合同行（客户的公司日常开销即此类）：本次未入库，也未牵连旧行。
        "expense_rows_dropped_no_contract": void_inputs.dropped_no_contract,
        # Count canonical rows, not project-side invalidations.  One attribution
        # moved P→Q touches two revisions/audits but is still one synced row.
        "expense_attributions_synced": attributions_synced,
        "expense_attribution_duplicates_skipped": attribution_duplicates_skipped,
        # 同一业务行换了导出视图：原生数据ID键接管旧复合/内容键（旧归因让位、旧事实行作废）
        "expense_attribution_legacy_takeovers": attribution_legacy_takeovers,
        # 原生键已是权威、来行是旧视图的重复导出：跳过并作废来行，不降级
        "expense_attribution_legacy_skipped": attribution_legacy_skipped,
        # 本批因键形态接管/跳过而作废的事实行（不在 expense_rows_voided 里；减钱动作，回执单列）
        "expense_rows_voided_by_identity": len(identity_voided_raw_ids),
        # 无序号的 EXP 内容键归因与带序号原生行同单号但内容摘要对不上：未接管，需人工治理
        "expense_attribution_legacy_unresolved": attribution_legacy_unresolved,
        # 从未建成归因、却与本批原生行同一业务身份的旧键事实行：一并作废（看板不双计）
        "expense_attribution_legacy_orphans_voided": attribution_legacy_orphans_voided,
        # 接管时金额与旧行不同的次数（源端更正金额属合法，但必须可复核）
        "expense_attribution_legacy_takeovers_amount_changed": takeovers_amount_changed,
        # 接管所在报销单在旧键域下仍生效且不在本表的其它明细行数：>0 提示本表未完整覆盖该单
        "expense_attribution_legacy_siblings_active": legacy_siblings_active,
        "expense_attribution_unowned_skipped": attribution_unowned_skipped,
        "workbook_projects_bumped": len(changed_project_ids),
        "import_mode": mode,
    }


def _load_inventory(session: Session, result: TransformResult, batch_id: int, snapshot_date: date,
                    operated_by: str | None = None, audit_overwrites: bool = False) -> dict:
    # K3 核查：库存快照只进 inventory 表，不是任何项目工作簿（V2）可见事实——
    # 项目成本口径只由 maintenance_cost.recompute 从采购/销售事实派生，故本路径
    # 不挂 workbook revision 失效（写了也只是冗余 bump）。
    # 1) 商品身份解析（与订单路径同口径：别名/合并重定向）+ alias
    resolution, new_parts = _resolve_line_parts(session, result.inventory, is_sales=False)
    _upsert_aliases(session, result.inventory, resolution)

    # 2) 同 (pn_std, warehouse) 求和（实测 15 组重复，§摸底）。
    #    物理键是 pn_std+warehouse，每组只能落一个 part_id。身份选择规则（确定化，
    #    与行迭代顺序无关）：优先「未被重定向」成员（canonical==组 pn_std）；
    #    若全员重定向，取候选 part_id 最小者。若组内重定向到多个不同 part（极罕见：
    #    两个仅大小写不同的 pn_raw 各自被别名指向不同型号），告警——合并后的数量
    #    会整体记到选中型号，另一型号的库存可见性丢失。
    agg: dict[tuple, dict] = {}
    for r in result.inventory:
        key = (r["pn_std"], r["warehouse"])
        pid, canonical = resolution[r["pn_raw"]]
        is_identity = canonical == r["pn_std"]
        if key not in agg:
            agg[key] = {**r, "source_qty": Decimal("0"),
                        "_part_id": pid, "_identity": is_identity, "_targets": set()}
        g = agg[key]
        g["source_qty"] += r["source_qty"]
        g["_targets"].add(pid)
        # 身份优先级：identity 成员 > 非 identity；同级取 part_id 最小（确定化）
        better = (is_identity and not g["_identity"]) or \
                 (is_identity == g["_identity"] and pid < g["_part_id"])
        if better:
            g["_part_id"], g["_identity"] = pid, is_identity
    for key, g in agg.items():
        if len(g["_targets"]) > 1:
            _log.warning("库存组 %s 重定向到多个型号 %s，数量归到 part_id=%s",
                         key, sorted(g["_targets"]), g["_part_id"])

    rows = [{
        "raw_inventory_id": r["raw_inventory_id"], "part_id": r["_part_id"],
        "pn_std": r["pn_std"], "warehouse": r["warehouse"], "source_qty": r["source_qty"],
        "description": r["description"], "brand": r["brand"],
        "machine_or_part": r["machine_or_part"], "unit": r["unit"],
        "snapshot_date": snapshot_date, "import_batch_id": batch_id,
    } for r in agg.values()]

    # 覆盖留痕（🥉/§3）：库存快照恒覆盖 source_qty（latest-wins），先取既有量，量变则记 before/after。
    before_q: dict[tuple, tuple] = {}
    if audit_overwrites:
        wh_pairs = {(r["pn_std"], r["warehouse"]) for r in rows}
        pn_list = list({r["pn_std"] for r in rows})
        for chunk in _chunks(pn_list):
            for iid, pn, wh, sq, pid in session.execute(
                select(Inventory.id, Inventory.pn_std, Inventory.warehouse,
                       Inventory.source_qty, Inventory.part_id)
                .where(Inventory.pn_std.in_(chunk))
            ).all():
                if (pn, wh) in wh_pairs:
                    before_q[(pn, wh)] = (iid, sq, pid)

    # 3) upsert (pn_std,warehouse)：覆盖 source_qty/snapshot/批次，不动 manual_qty/is_qty_overridden/safety_stock
    for chunk in _chunks(rows):
        stmt = pg_insert(Inventory).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Inventory.pn_std, Inventory.warehouse],
            set_={
                "source_qty": stmt.excluded.source_qty,
                "snapshot_date": stmt.excluded.snapshot_date,
                "part_id": stmt.excluded.part_id,
                "description": stmt.excluded.description, "brand": stmt.excluded.brand,
                "machine_or_part": stmt.excluded.machine_or_part, "unit": stmt.excluded.unit,
                "import_batch_id": stmt.excluded.import_batch_id,
            },
        )
        session.execute(stmt)

    if audit_overwrites and before_q:
        entries = []
        for r in rows:
            prev = before_q.get((r["pn_std"], r["warehouse"]))
            if prev is None:
                continue
            iid, old_qty, old_pid = prev
            # 数量或商品身份(part_id，别名/合并改判后可变)任一变化都留痕（与订单行口径一致）
            if old_qty != r["source_qty"] or old_pid != r["part_id"]:
                entries.append((iid,
                    {"source_qty": _jsonable(old_qty), "part_id": old_pid},
                    {"source_qty": _jsonable(r["source_qty"]), "part_id": r["part_id"],
                     "snapshot_date": _jsonable(snapshot_date)}))
        _audit_overwrites(session, "inventory_overwrite", "inventory", entries, operated_by, batch_id)

    return {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": len(rows),
        "fact_rows_skipped": 0,
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "rows_excluded_warehouse": result.rows_excluded_warehouse,
        "merged_pn_warehouse": len(result.inventory) - len(rows),
        "new_parts": new_parts,
    }
