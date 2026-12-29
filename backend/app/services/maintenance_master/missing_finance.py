"""缺行时按原导出身份判定回款及里程碑的作废意图。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.maintenance_project_operations import MaintenanceCollectionSnapshot
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import _current_contracts
from app.services.maintenance_master.export_lines import _v2_receipt_row_values
from app.services.maintenance_master.layout import V2_RECEIPT_BASE_FIELDS, V2_SHEET_RECEIPTS
from app.services.maintenance_master.merge import _V2MergeContext
from app.services.maintenance_master.metadata import _decode_base_hashes, _decode_row_ids
from app.services.maintenance_master.parse_finance import _v2_parse_plan, _v2_parse_receipts
from app.services.maintenance_master.plans import V2MilestoneChange
from app.services.maintenance_workbook_v2_values import _v2_row_base_hash


def receipt_changes(
    db: Session, project_id: str, receipt_ws, meta: dict[str, str],
    merge: _V2MergeContext, will_void_rows: list[dict],
) -> tuple[ec.CollectionOp, ...]:
    receipt_ops = tuple(_v2_parse_receipts(
        db, project_id, receipt_ws, merge))
    # 05 缺行=作废：只允许命中导出时由 HMAC 签名的稳定 collection_id。
    # 导出之后新产生的回款不在 envelope 中，不能被旧文件误删。
    export_receipt_ids = _decode_row_ids(meta.get("receipt_row_ids"))
    receipt_headers = [str(cell.value or "") for cell in receipt_ws[1]]
    try:
        entity_index = receipt_headers.index("实体ID")
    except ValueError as exc:
        raise WorkbookError(
            "template_column_missing",
            "05_实收回款缺少隐藏实体ID列，请重新下载项目总表",
        ) from exc
    uploaded_receipt_ids = {
        str(row[entity_index]).strip()
        for row in receipt_ws.iter_rows(min_row=2, values_only=True)
        if row and row[entity_index] not in (None, "")
    }
    missing_receipt_ids = sorted(export_receipt_ids - uploaded_receipt_ids)
    if missing_receipt_ids:
        contracts_by_id = {
            contract.project_contract_id: contract
            for contract in _current_contracts(db, project_id)
        }
        parsed_receipt_keys = {
            (operation.project_contract_id, operation.report_month)
            for operation in receipt_ops
            if operation.project_contract_id
        }
        implicit_voids: list[ec.CollectionOp] = []
        for collection_id in missing_receipt_ids:
            snapshot = db.get(MaintenanceCollectionSnapshot, collection_id)
            if (
                snapshot is None
                or snapshot.project_id != project_id
                or snapshot.status != "confirmed"
            ):
                raise WorkbookError(
                    "collection_not_found",
                    "导出后的实收回款已不存在、已作废或不属于本项目，请重新下载",
                )
            contract = contracts_by_id.get(snapshot.project_contract_id)
            if contract is None:
                raise WorkbookError(
                    "collection_contract_not_current",
                    "导出后的实收回款关联合同已失效，请重新下载并先处理合同关系",
                )
            if (
                snapshot.project_contract_id,
                snapshot.report_month,
            ) in parsed_receipt_keys:
                raise WorkbookError(
                    "receipt_identity_lost",
                    "05_实收回款中仍有相同合同和月份的行，但隐藏实体ID已丢失；"
                    "为避免把保留的回款误作废，请重新下载项目总表后修改",
                )
            # 2.7.0 行级冲突：删行=作废时若服务端该快照已变，未接管则跳过
            exported_hash = _decode_base_hashes(
                meta.get("receipt_base_hashes")).get(collection_id)
            if exported_hash is not None and _v2_row_base_hash(
                    _v2_receipt_row_values(snapshot, contract.contract_no),
                    V2_RECEIPT_BASE_FIELDS) != exported_hash:
                if not merge.record_row_conflict(
                        sheet=V2_SHEET_RECEIPTS,
                        row_label=(
                            f"{contract.contract_no} "
                            f"{snapshot.report_month:%Y-%m}"),
                        entity_id=collection_id,
                        action="删行=作废（服务端该行已变）"):
                    continue
            merge.guard(
                sheet=V2_SHEET_RECEIPTS, entity_id=collection_id,
                row_label=(f"{contract.contract_no} "
                           f"{snapshot.report_month:%Y-%m}"),
                values=_v2_receipt_row_values(snapshot, contract.contract_no),
                fields=V2_RECEIPT_BASE_FIELDS)
            implicit_voids.append(ec.CollectionOp(
                operation="VOID",
                project_contract_id=contract.project_contract_id,
                contract_no=contract.contract_no,
                report_month=snapshot.report_month,
                cumulative_amount=None,
                receipt_reference=None,
                remark=None,
                collection_status=None,
            ))
            will_void_rows.append({
                "sheet": V2_SHEET_RECEIPTS,
                "entity_id": collection_id,
                "label": (
                    f"{contract.contract_no} "
                    f"{snapshot.report_month:%Y-%m}"
                ),
                "reason": "上传文件缺行",
            })
        receipt_ops = receipt_ops + tuple(implicit_voids)
    return receipt_ops


def milestone_changes_for_sheet(
    db: Session, project_id: str, plan_ws, meta: dict[str, str], will_void_rows: list[dict],
) -> tuple[V2MilestoneChange, ...]:
    milestone_changes = tuple(_v2_parse_plan(db, project_id, plan_ws))
    # 02 缺行=作废（2026-08-20 用户三连问）：只命中导出时存在的里程碑
    export_plan_ids = _decode_row_ids(meta.get("plan_row_ids"))
    plan_headers = [str(cell.value or "") for cell in plan_ws[1]]
    entity_index = plan_headers.index("实体ID")
    uploaded_plan_ids = {
        str(row[entity_index]).strip()
        for row in plan_ws.iter_rows(min_row=2, values_only=True)
        if row and row[entity_index] not in (None, "")
    }
    # Parser intentionally elides unchanged rows.  Missing-row detection
    # must compare the physical uploaded identity set, not the mutation
    # list, otherwise every unchanged milestone is silently voided.
    extra_voids = sorted(export_plan_ids - uploaded_plan_ids)
    if extra_voids:
        from app.models.maintenance_manager import MaintenanceCollectionMilestone

        for mid in extra_voids:
            ms = db.get(MaintenanceCollectionMilestone, mid)
            if ms is None or not ms.is_active or ms.project_id != project_id:
                raise WorkbookError(
                    "milestone_not_found",
                    "导出后的回款计划已不存在、已作废或不属于本项目，请重新下载",
                )
            contract_no = next(
                (c.contract_no for c in _current_contracts(db, project_id)
                 if c.project_contract_id == ms.project_contract_id), "")
            if not contract_no:
                raise WorkbookError(
                    "milestone_contract_not_current",
                    "导出后的回款计划关联合同已失效，请重新下载并先处理合同关系",
                )
            milestone_changes = milestone_changes + (V2MilestoneChange(
                operation="VOID", contract_no=contract_no, sequence=ms.sequence,
                planned_date=None, date_precision="day", planned_amount=None,
                entity_id=mid, base_version=None),)
            will_void_rows.append({"sheet": "02_回款计划", "entity_id": mid,
                                   "label": f"第{ms.sequence}期", "reason": "上传文件缺行"})
    return milestone_changes
