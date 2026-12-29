"""写入费用报销、实收回款及计划里程碑。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import FProjectExpense
from app.models.maintenance_manager import MaintenanceCollectionMilestone
from app.models.maintenance_project import MaintenanceProjectContract
from app.models.maintenance_project_operations import (
    MaintenanceProjectExpenseAttribution,
    MaintenanceProjectWorkbookState,
)
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_collection_milestones import write_collection_milestone
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.layout import V2_SHEET_RECEIPTS
from app.services.maintenance_master.plans import MasterV2Plan


def _apply_v2_expenses_and_receipts(
    db: Session,
    plan: MasterV2Plan,
    *,
    receipt_ops: tuple[ec.CollectionOp, ...],
    workbook_state: MaintenanceProjectWorkbookState,
    operated_by: str,
    import_batch_id: str,
    audit_reason: str,
) -> tuple[list[dict], bool]:
    """应用 04 和 05，返回需并入整本回执的作废提示及实际变更标记。"""
    operating_fact_changed = False
    receipt_voided_rows: list[dict] = []
    if plan.expense_updates or receipt_ops:
        inner_result = ec.apply(
            db,
            ec.WorkbookPlan(plan.project_id, plan.expense_updates, receipt_ops),
            operated_by=operated_by,
            import_batch_id=import_batch_id,
            commit=False,
            workbook_state=workbook_state,
            bump_revision=False,
            track_change=True,
        )
        operating_fact_changed = bool(inner_result.pop("_operating_fact_changed", False))
        # D-02 作废优先（05）：共享写路径跳过的已作废月份并入本表的行级回执，
        # 与 06 表 voided_rows 同一形状；05 导出只带 confirmed 行，V2 解析器把
        # 落在作废月上的新行当 UPDATE 送来，不带回执用户以为改成了。
        receipt_voided_rows = [
            {**item, "sheet": V2_SHEET_RECEIPTS}
            for item in inner_result.get("voided_rows", ())
        ]
    # 04 作废（显式 VOID + 缺行=作废）：软删标记，读侧从此不导出（#264 契约）。
    for raw_line_id in plan.expense_voids:
        expense = db.scalar(select(FProjectExpense).where(FProjectExpense.raw_line_id == raw_line_id))
        if expense is None or expense.data_status == "已作废":
            continue
        expense.data_status = "已作废"
        attribution = db.get(
            MaintenanceProjectExpenseAttribution, f"bxd:{raw_line_id}")
        if attribution is None or attribution.project_id != plan.project_id:
            raise WorkbookError(
                "expense_not_in_project", "报销归因已变化，请重新下载")
        attribution.raw_status = "已作废"
        attribution.status_mapping_state = "mapped"
        attribution.normalized_status = "void"
        attribution.status_mapping_version = ec.PROTOCOL_VERSION
        attribution.version += 1
        _write_audit(db, project_id=plan.project_id,
                     entity_type="project_expense", entity_id=raw_line_id,
                     action="VOID", operated_by=operated_by, reason=audit_reason,
                     before={"data_status": None})
        operating_fact_changed = True
    return receipt_voided_rows, operating_fact_changed


def _apply_v2_milestones(
    db: Session,
    plan: MasterV2Plan,
    *,
    current_contract_by_no: dict[str, MaintenanceProjectContract],
    operated_by: str,
    audit_reason: str,
) -> bool:
    """按实体 ID 锁定并复核 02 回款计划，新增期次须确认目标未占用。"""
    operating_fact_changed = False
    milestone_entity_ids = {
        change.entity_id
        for change in plan.milestone_changes
        if change.entity_id is not None
    }
    locked_milestones = list(db.scalars(
        select(MaintenanceCollectionMilestone)
        .where(
            MaintenanceCollectionMilestone.milestone_id.in_(
                milestone_entity_ids
            )
        )
        .order_by(MaintenanceCollectionMilestone.milestone_id)
        .with_for_update()
    ).all()) if milestone_entity_ids else []
    if (
        {milestone.milestone_id for milestone in locked_milestones}
        != milestone_entity_ids
        or any(
            milestone.project_id != plan.project_id
            or not milestone.is_active
            for milestone in locked_milestones
        )
    ):
        raise WorkbookError(
            "milestone_not_found",
            "回款计划已不存在、已作废或不属于本项目，请重新下载",
        )
    milestones_by_id = {
        milestone.milestone_id: milestone for milestone in locked_milestones
    }
    create_coordinates: set[tuple[str, int]] = set()
    for change in plan.milestone_changes:
        contract = current_contract_by_no.get(change.contract_no)
        if contract is None:
            raise WorkbookError(
                "contract_not_found",
                f"合同 {change.contract_no} 已不是本项目当前合同，请重新下载",
            )
        existing = (
            milestones_by_id.get(change.entity_id)
            if change.entity_id is not None else None
        )
        if existing is not None:
            # The hidden ID is the identity.  Editable contract/sequence cells
            # are attributes only and may never redirect UPDATE/VOID to a
            # different row.
            if (
                existing.project_contract_id != contract.project_contract_id
                or existing.sequence != change.sequence
            ):
                raise WorkbookError(
                    "milestone_identity_mismatch",
                    "回款计划的合同或期次已变化，请重新下载",
                )
            if (
                change.base_version is not None
                and existing.version != change.base_version
            ):
                raise WorkbookError(
                    "stale_row",
                    f"合同 {change.contract_no} 第 {change.sequence} 期已被更新",
                )
        if change.operation == "VOID":
            if existing is None:
                raise WorkbookError(
                    "void_target_missing",
                    "作废行缺少可验证的回款计划实体ID",
                )
            existing.is_active = False
            existing.version += 1
            _write_audit(db, project_id=plan.project_id,
                         entity_type="collection_milestone",
                         entity_id=existing.milestone_id, action="VOID",
                         operated_by=operated_by, reason=audit_reason,
                         after={"contract_no": change.contract_no,
                                "sequence": change.sequence})
            operating_fact_changed = True
            continue
        if change.operation == "CREATE":
            coordinate = (contract.project_contract_id, change.sequence)
            if coordinate in create_coordinates:
                raise WorkbookError(
                    "milestone_target_conflict",
                    f"合同 {change.contract_no} 第 {change.sequence} 期在工作簿中重复新建",
                )
            create_coordinates.add(coordinate)
            coordinate_owner = db.scalar(
                select(MaintenanceCollectionMilestone)
                .where(
                    MaintenanceCollectionMilestone.project_contract_id
                    == contract.project_contract_id,
                    MaintenanceCollectionMilestone.sequence == change.sequence,
                )
                .with_for_update()
            )
            if coordinate_owner is not None:
                raise WorkbookError(
                    "milestone_target_conflict",
                    f"合同 {change.contract_no} 第 {change.sequence} 期已有回款计划，请重新下载",
                )
        elif existing is None:
            raise WorkbookError(
                "milestone_not_found",
                "更新行缺少可验证的回款计划实体ID",
            )
        milestone = write_collection_milestone(
            db, project_id=plan.project_id, project_contract_id=contract.project_contract_id,
            sequence=change.sequence, planned_date=change.planned_date,
            planned_amount=change.planned_amount,
            completeness_state=(
                "complete" if change.planned_date and change.planned_amount
                else "date_only" if change.planned_date else "amount_only"
            ),
            source="project_master_v2", date_precision=change.date_precision, operator=operated_by,
        )
        milestone.is_active = True
        operating_fact_changed = True
    return operating_fact_changed
