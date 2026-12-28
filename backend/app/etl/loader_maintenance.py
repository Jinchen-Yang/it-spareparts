"""维保需求单导入，含字段保护、项目改挂和逐单保存点。"""
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.etl import mapping
from app.etl.loader_common import (
    MaintenanceImportLockEnvelope,
    WorkbookInvalidationConflictError,
    _AUDIT_IGNORE,
    _audit_overwrites,
    _bump_workbooks_for_changed_orders,
    _chunks,
    _jsonable,
    _log,
    _probe_assigned_project_ids,
    _resolve_line_parts,
    _upsert_aliases,
    _upsert_facts,
    _upsert_named_dim,
)
from app.etl.transform import SOFT_ERROR_TYPES, ErrorRec, TransformResult
from app.models.dimensions import DimCustomer
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder, MaintenanceManualCostOverride
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.models.system import SysAuditLog
from app.services import maintenance_cost_invalidation
from app.services import maintenance_project_operations as _project_ops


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
