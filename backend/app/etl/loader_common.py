"""入库共用的商品身份解析、事实写入、审计及工作簿版本控制。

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
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import case, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart, PartAlias
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.models.system import SysAuditLog
from app.services import maintenance_project_operations as _project_ops

_log = logging.getLogger("loader")
_CHUNK = 1000  # 每批行数，控制单语句参数数 < PostgreSQL 65535 上限
_MERGE_CHAIN_LIMIT = 10
# 覆盖留痕（🥉/§3）：upsert/库存覆盖既有行时写 before/after，超量只记汇总防审计爆量。
_AUDIT_OVERWRITE_MAX = 2000
_AUDIT_IGNORE = {"import_batch_id"}   # 变化检测忽略（每次导入必变，非业务冲突）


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

    def _respect_lock(field: str, normal):
        """采购人工维护过(locked_fields 含该字段)→ 一律保留人工值；否则走原优先级。
        "和氚云无 API、把服务器 PN 做成自治主数据"的地基：重导永不覆盖采购改过的字段。"""
        return case((DimPart.locked_fields.contains([field]), getattr(DimPart, field)),
                    else_=normal)

    for chunk in _chunks(list(part_attrs.values())):
        stmt = pg_insert(DimPart).values(chunk)
        # fill-if-empty：保留已有值，空则用新值（locked 字段则完全保留人工值）
        set_ = {
            "description": _respect_lock(
                "description", func.coalesce(DimPart.description, stmt.excluded.description)),
            "brand": _respect_lock(
                "brand", func.coalesce(DimPart.brand, stmt.excluded.brand)),
            "machine_or_part": _respect_lock(
                "machine_or_part",
                func.coalesce(DimPart.machine_or_part, stmt.excluded.machine_or_part)),
            "unit": _respect_lock("unit", func.coalesce(DimPart.unit, stmt.excluded.unit)),
            "pn_raw_sample": func.coalesce(DimPart.pn_raw_sample, stmt.excluded.pn_raw_sample),
            "needs_review": or_(DimPart.needs_review, stmt.excluded.needs_review),
        }
        if is_sales:
            # 销售可改写品类：新值非空优先（但采购锁定的品类不被覆盖）
            set_["category_major"] = _respect_lock(
                "category_major",
                func.coalesce(stmt.excluded.category_major, DimPart.category_major))
            set_["category_minor"] = _respect_lock(
                "category_minor",
                func.coalesce(stmt.excluded.category_minor, DimPart.category_minor))
        # Core upsert 不触发 ORM onupdate，须显式推进 updated_at（D-36 v1 /list 游标）；
        # 只在业务列真有变化时推进，重导同一文件不制造“伪变更”。墓碑冲突被下方 WHERE 跳过。
        business = sorted(set_)
        set_["updated_at"] = case(
            (tuple_(*(set_[k] for k in business)).is_distinct_from(
                tuple_(*(getattr(DimPart, k) for k in business))), func.now()),
            else_=DimPart.updated_at,
        )
        session.execute(stmt.on_conflict_do_update(
            index_elements=[DimPart.pn_std], set_=set_,
            where=(DimPart.status != "merged"),
        ))
    out: dict[str, int] = {}
    for chunk in _chunks(list(part_attrs.keys())):
        for pn, pid in session.execute(
            select(DimPart.pn_std, DimPart.id).where(DimPart.pn_std.in_(chunk))
        ).all():
            out[pn] = pid
    return out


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
