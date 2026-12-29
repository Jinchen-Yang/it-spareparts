"""V2 回款计划及实收回款校验。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_manager import MaintenanceCollectionMilestone
from app.models.maintenance_project import MaintenanceProjectContract
from app.models.maintenance_project_operations import MaintenanceCollectionSnapshot
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import (
    _current_contract_by_no,
    _resolve_plan_contract,
    _xsdd_contract_for_project,
)
from app.services.maintenance_master.export_lines import _v2_receipt_row_values
from app.services.maintenance_master.formatting import _is_example_row
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_RECEIPT_BASE_FIELDS,
    V2_SHEET_RECEIPTS,
)
from app.services.maintenance_master.merge import _V2MergeContext, _v2_merge_row
from app.services.maintenance_master.plans import V2MilestoneChange
from app.services.maintenance_workbook_v2_values import (
    _cell,
    _parse_v2_row_base_token,
    _v2_date,
    _v2_decimal,
)


def _v2_parse_plan(db: Session, project_id: str, ws) -> list[V2MilestoneChange]:
    headers = [str(cell.value or "") for cell in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    out: list[V2MilestoneChange] = []
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not row or all(value in (None, "") for value in row):
            continue
        if _is_example_row(row):
            continue
        operation = str(row[index["操作"]] or "").strip().upper()
        raw_entity = str(row[index["实体ID"]] or "").strip() or None
        if not operation and not raw_entity:
            continue
        if operation and operation not in {"CREATE", "UPDATE", "VOID"}:
            raise WorkbookError("invalid_operation", f"第 {row_no} 行操作必须是 CREATE、UPDATE 或 VOID")
        milestone = None
        if raw_entity:
            milestone = db.get(MaintenanceCollectionMilestone, raw_entity)
            if milestone is None or not milestone.is_active or milestone.project_id != project_id:
                raise WorkbookError(
                    "milestone_not_found",
                    f"第 {row_no} 行回款计划已不存在或已作废，请重新下载",
                )
        # VOID is identity-bound: editable contract/sequence cells never choose
        # the target.  This also makes a forged A-id/B-coordinate row harmless.
        if operation == "VOID":
            if milestone is None:
                raise WorkbookError("invalid_operation", f"第 {row_no} 行无实体ID不能 VOID")
            original_contract = db.get(
                MaintenanceProjectContract, milestone.project_contract_id)
            if original_contract is None or original_contract.project_id != project_id:
                raise WorkbookError(
                    "milestone_not_found",
                    f"第 {row_no} 行回款计划关联合同已不存在，请重新下载",
                )
            out.append(V2MilestoneChange(
                operation="VOID",
                contract_no=original_contract.contract_no,
                sequence=milestone.sequence,
                planned_date=milestone.planned_date,
                date_precision=milestone.date_precision,
                planned_amount=milestone.planned_amount,
                entity_id=raw_entity,
                base_version=(
                    int(row[index["基础版本"]])
                    if row[index["基础版本"]] not in (None, "") else None
                ),
            ))
            continue
        # 留空操作 + 已有实体行 = 与 03/04 同语义：改了才更新（diff 幂等），
        # 原样回传零变更（2026-08-20 用户三连问：改/删都要同步）。
        contract_no = str(row[index["合同编号"]] or "").strip()
        contract = _resolve_plan_contract(db, project_id, contract_no, row_no)
        sequence = int(row[index["期次"]])
        if not 1 <= sequence <= 24:
            raise WorkbookError("invalid_sequence", f"第 {row_no} 行期次必须为 1-24")
        precision = str(row[index["日期精度"]] or "day").strip()
        if precision not in {"day", "month"}:
            raise WorkbookError("invalid_date_precision", f"第 {row_no} 行日期精度只能是 day/month")
        amount = _v2_decimal(row[index["计划回款金额（含税）"]], row_no=row_no, label="计划回款金额", required=operation == "CREATE")
        planned_date = _v2_date(row[index["计划回款日期"]], row_no=row_no, label="计划回款", epoch=ws.parent.epoch)
        if operation not in ("VOID",) and not raw_entity and planned_date is None and amount is None:
            raise WorkbookError("incomplete_milestone", f"第 {row_no} 行计划日期和金额不能同时为空")
        note = str(row[index["备注"]] or "").strip() if "备注" in index else None
        if raw_entity:
            if (
                contract is None
                or contract.project_contract_id != milestone.project_contract_id
                or sequence != milestone.sequence
            ):
                raise WorkbookError(
                    "milestone_identity_mismatch",
                    f"第 {row_no} 行合同编号或期次不能修改；请新增目标节点后再作废原节点",
                )
            # 留空或 UPDATE：空单元格=保留现值；与现值 diff，未变化不下发
            # （原样回传零变更；writer 对 None 会当清空，故传生效值）。
            eff_date = planned_date if planned_date is not None else milestone.planned_date
            eff_amount = amount if amount is not None else milestone.planned_amount
            changed = (
                eff_date != milestone.planned_date
                or eff_amount != milestone.planned_amount
                or precision != milestone.date_precision
                or (note is not None and note != (milestone.follow_up_note or ""))
            )
            if not changed:
                continue
            out.append(V2MilestoneChange(
                operation="UPDATE", contract_no=contract_no, sequence=sequence,
                planned_date=eff_date, date_precision=precision,
                planned_amount=eff_amount,
                entity_id=raw_entity,
                base_version=int(row[index["基础版本"]]) if row[index["基础版本"]] not in (None, "") else None,
            ))
            continue
        out.append(V2MilestoneChange(
            operation="CREATE", contract_no=contract_no, sequence=sequence,
            planned_date=planned_date, date_precision=precision, planned_amount=amount,
            entity_id=None,
            base_version=int(row[index["基础版本"]]) if row[index["基础版本"]] not in (None, "") else None,
        ))
    return out


def _v2_parse_receipts(
    db: Session, project_id: str, ws, merge: _V2MergeContext,
) -> list[ec.CollectionOp]:
    headers = [str(cell.value or "") for cell in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    if V2_BASE_COLUMN not in index:
        raise WorkbookError("template_version_mismatch",
                            "05_实收回款列定义不是当前 V2.7 版本，请重新下载当前项目总表")
    out: list[ec.CollectionOp] = []
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not row or all(value in (None, "") for value in row):
            continue
        if _is_example_row(row):
            continue
        contract_no = str(row[index["合同编号"]] or "").strip()
        contract = (
            _current_contract_by_no(db, project_id, contract_no)
            if contract_no else None
        )
        if contract is None:
            if contract_no:
                # Validate availability only; contract creation is deferred to
                # apply after workbook-state/project locks.
                contract = _resolve_plan_contract(
                    db, project_id, contract_no, row_no)
            else:
                contract_no, contract = _xsdd_contract_for_project(
                    db, project_id, row_no)
        month = _v2_date(row[index["报告月份"]], row_no=row_no, label="报告月份", epoch=ws.parent.epoch)
        if month is None:
            raise WorkbookError("invalid_month", f"第 {row_no} 行报告月份不能为空")
        # Excel 日期单元格通常保存为某月任意一天；数据库快照的身份键是
        # “月份”，并由约束强制 day=1。解析边界统一归一，避免 validate 通过、
        # apply 到 commit 才 500（生产 2026-08-26 已出现）。
        month = month.replace(day=1)
        amount = _v2_decimal(row[index["累计实收金额（含税）"]], row_no=row_no, label="累计实收金额", required=True)
        existing = (
            db.scalar(select(MaintenanceCollectionSnapshot).where(
                MaintenanceCollectionSnapshot.project_contract_id
                == contract.project_contract_id,
                MaintenanceCollectionSnapshot.report_month == month,
            ))
            if contract is not None else None
        )
        # 行级基线三路合并：带实体ID的既有行未触碰则跳过（05 的缺行=作废
        # 对账以文件实体ID列为准，与本 ops 列表无关）。
        raw_receipt_id = str(_cell(row, index, "实体ID") or "").strip()
        if existing is not None and raw_receipt_id:
            baseline = _parse_v2_row_base_token(
                _cell(row, index, V2_BASE_COLUMN), sheet="05_实收回款",
                entity_id=raw_receipt_id, row_no=row_no)
            server_values = _v2_receipt_row_values(
                existing, contract_no or "")
            merged_row = _v2_merge_row(
                sheet="05_实收回款", row_label=(
                    f"{server_values.get('合同编号') or ''}"
                    f"/{server_values.get('报告月份') or ''}"),
                entity_id=raw_receipt_id,
                row=row, index=index, base_fields=V2_RECEIPT_BASE_FIELDS,
                server_values=server_values, baseline=baseline, ctx=merge)
            if merged_row is None:
                continue
            merge.guard(
                sheet=V2_SHEET_RECEIPTS, entity_id=existing.collection_id,
                row_label=(f"{server_values.get('合同编号') or ''}"
                           f"/{server_values.get('报告月份') or ''}"),
                values=server_values, fields=V2_RECEIPT_BASE_FIELDS)
            # 同 03：下游 CollectionOp 直接读整行，必须读 rebase 后的值。
            row = merged_row
            # 金额在合并**之前**解析过一次（与「先拿 month 查 existing」同一段），
            # 那份是导出时的旧值；未触碰时必须改读 rebase 后的服务端现值，否则
            # 「只改备注」的上传会把他人改过的累计实收静默改回去（2026-09-08 审查 P1）。
            # month 不必重解析：它不在 V2_RECEIPT_BASE_FIELDS 里，rebase 不碰它；
            # 而且它是查 existing 的身份键，必须先于合并解析——身份键永远不进基线字段。
            amount = _v2_decimal(
                row[index["累计实收金额（含税）"]], row_no=row_no,
                label="累计实收金额", required=True)
        out.append(ec.CollectionOp(
            operation="UPDATE" if existing is not None else "CREATE",
            project_contract_id=(contract.project_contract_id if contract else ""),
            contract_no=contract_no,
            report_month=month, cumulative_amount=amount,
            receipt_reference=str(row[index["回款凭证号"]] or "").strip() or None,
            remark=str(row[index["备注"]] or "").strip() or None,
            # 状态留空 = 不动（与独立 05 上传 ``_parse_collections`` 同口径）：传 None
            # 让共享写路径沿用原状态。此前折成 confirmed，导出不带的 unconfirmed 月
            # 补一行就被静默确认（D-16 09-07 再复核）。自由文本不在此拦，由共享写
            # 路径按行拒成 422 invalid_status。
            collection_status=str(row[index["状态"]] or "").strip() or None,
        ))
    return out
