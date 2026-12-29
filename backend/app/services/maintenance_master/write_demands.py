"""写入备件成本及需求事实。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.models.system import SysImportBatch
from app.services import maintenance_field_protection as field_protection
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.cost_writes import (
    _cascade_void_site_lines,
    _merge_manual_cost_to_line,
    _recompute_line_amounts,
)
from app.services.maintenance_master.plans import MasterV2Plan


def _apply_v2_demand_costs(
    db: Session,
    plan: MasterV2Plan,
    *,
    workbook_states: dict[str, MaintenanceProjectWorkbookState],
    apply_operation_key: str | None,
    operated_by: str,
    import_batch_id: str,
    audit_reason: str,
) -> bool:
    """应用 03 需求明细和成本，整单作废复用预锁的项目工作簿状态。"""
    operating_fact_changed = False
    # 手工新增行需要一个 import_batch（NOT NULL FK）
    manual_batch: SysImportBatch | None = None
    if any(r.is_create for r in plan.cost_refills):
        manual_batch = SysImportBatch(
            filename="manual-maintenance-line-workbook.xlsx",
            file_type="maintenance",
            file_hash=hashlib.sha256(
                f"manual-line:{apply_operation_key or import_batch_id}".encode(
                    "utf-8"
                )
            ).hexdigest(),
            uploaded_by=operated_by,
            rows_total=sum(r.is_create for r in plan.cost_refills),
            rows_inserted=sum(r.is_create for r in plan.cost_refills),
            status="success",
            report_json={"source": "workbook_manual_create",
                         "project_id": plan.project_id},
        )
        db.add(manual_batch)
        db.flush()

    demand_reprice_line_ids: set[int] = set()
    for refill_index, refill in enumerate(plan.cost_refills):
        if refill.is_create:
            base_line_no = db.scalar(
                select(func.coalesce(func.max(FMaintenanceLine.line_no), 0))
                .where(FMaintenanceLine.order_id == refill.order_id)) or 0
            stable_create_identity = "|".join([
                plan.export_id or import_batch_id,
                plan.file_sha256 or import_batch_id,
                "parts",
                str(refill_index),
                str(refill.order_id),
                str(refill.part_id),
            ])
            new_line = FMaintenanceLine(
                raw_line_id=(
                    "manual-line:"
                    + hashlib.sha256(
                        stable_create_identity.encode("utf-8")
                    ).hexdigest()[:48]
                ),
                order_id=refill.order_id,
                line_no=int(base_line_no) + 1,
                part_id=refill.part_id,
                pn_std=refill.pn, pn_raw=refill.pn,
                description=refill.description,
                qty=refill.qty, return_qty=refill.return_qty or Decimal(0),
                serial_numbers=refill.serial_numbers,
                line_note=refill.note,
                edited_source="workbook_manual",
                is_active=True,
                import_batch_id=manual_batch.id,
            )
            if refill.unit_cost_ex_tax is not None:
                new_line.cost_source = "manual"
                new_line.cost_tax_basis = "ex"
                _recompute_line_amounts(new_line, unit_cost_ex_tax=refill.unit_cost_ex_tax,
                                        unit_cost_inc_tax=refill.unit_cost_inc_tax)
            db.add(new_line)
            db.flush()
            if refill.unit_cost_ex_tax is not None:
                db.add(MaintenanceManualCostOverride(
                    line_id=new_line.id,
                    unit_cost_ex_tax=refill.unit_cost_ex_tax,
                    unit_cost_inc_tax=refill.unit_cost_inc_tax,
                    reason=refill.reason, active=True, version=1,
                    updated_by=operated_by))
            # 新行无论是否同时填了人工价都进入权威取价瀑布：自动采购/销售
            # 证据优先，人工 override 只在自动证据仍缺失时兜底。
            demand_reprice_line_ids.add(new_line.id)
            _write_audit(db, project_id=plan.project_id,
                         entity_type="maintenance_line", entity_id=new_line.id,
                         action="CREATE", operated_by=operated_by, reason=audit_reason,
                         after={"pn": refill.pn, "qty": str(refill.qty),
                                "order_no": refill.order_no})
            operating_fact_changed = True
            continue

        line = db.get(FMaintenanceLine, refill.line_id)
        if line is None:
            raise WorkbookError("line_not_found",
                                f"备件行 {refill.line_id} 已不存在，请重新下载")
        if refill.operation == "VOID":
            if line.is_active:
                line.is_active = False
                line.voided_at = datetime.now(timezone.utc)
                line.voided_by = operated_by
                line.void_reason = audit_reason
                cascaded = _cascade_void_site_lines(
                    db, line, project_id=plan.project_id)
                _write_audit(db, project_id=plan.project_id,
                             entity_type="maintenance_line", entity_id=line.id,
                             action="VOID", operated_by=operated_by, reason=audit_reason,
                             after={"cascaded_site_lines": cascaded})
                operating_fact_changed = True
            continue

        # UPDATE：先归一化再计算真实差异，成本与保护使用同一组最终值。
        protection_before = field_protection.snapshot_fields(line)
        proposed = {
            key: field_protection.normalized_value(key, value)
            for key, value in {
                "pn_std": refill.pn, "pn_raw": refill.pn,
                "part_id": refill.part_id, "description": refill.description,
                "qty": refill.qty, "return_qty": refill.return_qty,
                "serial_numbers": refill.serial_numbers, "line_note": refill.note,
            }.items() if value is not None
        }
        actual_fields = field_protection.changed_fields(protection_before, proposed)
        before = {
            key: str(protection_before[key]) if isinstance(protection_before[key], Decimal)
            else protection_before[key] for key in sorted(actual_fields)
        }
        for key in sorted(actual_fields):
            setattr(line, key, proposed[key])
        if "part_id" in actual_fields:
            # 真正换绑才停用旧身份价格；等值 PN 回传不能丢失人工证据。
            stale_override = db.scalar(
                select(MaintenanceManualCostOverride).where(
                    MaintenanceManualCostOverride.line_id == line.id,
                    MaintenanceManualCostOverride.active.is_(True),
                )
            )
            if stale_override is not None:
                stale_override.active = False
                stale_override.version += 1
                stale_override.updated_by = operated_by
        if actual_fields & field_protection.PN_IDENTITY_FIELDS:
            demand_reprice_line_ids.add(line.id)
        if actual_fields & {"qty", "return_qty"}:
            _recompute_line_amounts(line)
        # 人工成本（写 override + 合并主表，沿用既有语义）
        cost_changed = False
        if refill.unit_cost_ex_tax is not None or refill.reason is not None:
            cost_changed = _merge_manual_cost_to_line(
                db, refill, operated_by=operated_by)
        # 来源身份保持原值；旧整行保护也不因新增字段证据而自动解除。
        field_protection.record_manual_changes(
            line, before=protection_before, operated_by=operated_by,
            source="workbook_manual",
        )
        if before or cost_changed:
            after = {
                key: str(getattr(line, key)) if isinstance(getattr(line, key), Decimal)
                else getattr(line, key) for key in sorted(actual_fields)
            }
            after["manual_override"] = dict(line.manual_override or {})
            if refill.unit_cost_ex_tax is not None:
                after["cost"] = str(refill.unit_cost_ex_tax)
            if refill.reason is not None:
                after["cost_reason"] = refill.reason
            _write_audit(db, project_id=plan.project_id,
                         entity_type="maintenance_line", entity_id=line.id,
                         action="UPDATE", operated_by=operated_by, reason=audit_reason,
                         before=before or None, after=after)
            operating_fact_changed = True
    # 行级作废的整单级联：被 VOID 的行所属需求单若活动行归零 → 整单墓碑
    # （需求单搜索消失、氚云重传不复活；恢复走 demands 页面既有入口）。
    db.flush()  # Session autoflush=False：先把 is_active=False 刷库，级联计数才准
    voided_order_ids = {
        line.order_id
        for line in (
            db.get(FMaintenanceLine, r.line_id)
            for r in plan.cost_refills if r.operation == "VOID"
        )
        if line is not None
    }
    if voided_order_ids:
        from app.services import maintenance_demands as _demands

        raw_ids = db.scalars(
            select(FMaintenanceOrder.raw_order_id).where(
                FMaintenanceOrder.id.in_(voided_order_ids))
        ).all()
        try:
            cascaded = _demands.cascade_tombstone_orders(
                db, source_order_ids=list(raw_ids),
                operated_by=operated_by,
                reason=f"{audit_reason}（行全部作废级联）",
                _prelocked_states=workbook_states,
            )
        except _demands.DeleteIntentConflict as exc:
            raise WorkbookError(
                "stale_workbook",
                "需求单状态或项目归属已变化，请重新下载项目总表后再操作",
            ) from exc
        if cascaded:
            # entity_id 是 varchar(64)，不能把多张 source_order_id 逗号拼接到一行。
            # 每张单独立审计也让后续检索/追责无需再拆字符串。
            for source_order_id in cascaded:
                _write_audit(
                    db,
                    project_id=plan.project_id,
                    entity_type="maintenance_order",
                    entity_id=source_order_id,
                    action="VOID",
                    operated_by=operated_by,
                    reason=audit_reason,
                    after={
                        "cascaded_order": source_order_id,
                        "cascade_count": len(cascaded),
                    },
                )
    if demand_reprice_line_ids:
        # 与 WBDD/采购导入共用同一权威价格瀑布；commit=False 保持整本工作簿
        # “全成或全败”。这一步也会清除 PN 变化前的旧成本 provenance。
        from app.services import maintenance_cost as _maintenance_cost

        db.flush()
        try:
            _maintenance_cost.recompute(
                db,
                commit=False,
                line_ids=demand_reprice_line_ids,
            )
        except _maintenance_cost.MaintenanceCostRecomputeBusy as exc:
            raise WorkbookError("cost_recompute_busy", str(exc)) from exc
    return operating_fact_changed
