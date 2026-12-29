"""在同一版本锁内生成各工作表和签名元数据。"""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceCollectionSnapshot,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services import maintenance_expense_collection_workbook as ec
from app.services.excel_text_safety import SafeTextWorkbook
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import (
    _canonical_contract_read_model,
    _current_contracts,
    _v2_editable_contracts,
)
from app.services.maintenance_master.export_lines import (
    _v2_build_expense,
    _v2_build_parts,
    _v2_build_receipts,
)
from app.services.maintenance_master.export_overview import _v2_build_overview, _v2_build_plan
from app.services.maintenance_master.export_reference import (
    _v2_build_dictionary,
    _v2_build_return_ledger,
    _v2_build_usage,
)
from app.services.maintenance_master.layout import (
    V2_ALL_SHEETS,
    V2_PROTOCOL_ID,
    V2_SHEET_EXPENSE,
    V2_SHEET_META,
    V2_SHEET_OVERVIEW,
    V2_SHEET_PLAN,
    V2_SHEET_RECEIPTS,
    V2_SHEET_SITE,
    V2_TEMPLATE_VERSION,
)
from app.services.maintenance_master.metadata import (
    _encode_base_hashes,
    _encode_row_ids,
    _v2_sign_meta_rows,
)
from app.services.maintenance_master.scope import _expected_expense_ids
from app.services.maintenance_master.values import _assigned_lines
from app.services.maintenance_workbook_part_actuals import V2_SHEET_PARTS


def export_project(
    db: Session,
    *,
    project_id: str,
    site_builder: Callable[[SafeTextWorkbook, Session, str], dict[str, str]],
    sheets: tuple[str, ...] | None = None,
) -> bytes | None:
    if db.scalar(
        select(MaintenanceProject.project_id).where(
            MaintenanceProject.project_id == project_id
        )
    ) is None:
        return None
    # Freeze one coherent project snapshot for the complete multi-query export.
    # Every V2-visible writer takes this state row before project/fact rows, so
    # holding it through workbook serialization prevents a mixed-sheet download
    # instead of merely making that freshly downloaded file immediately stale.
    from app.services import maintenance_project_operations as operations

    workbook_state = operations.lock_workbook_states(
        db,
        project_ids={project_id},
    )[project_id]
    project = db.scalar(
        select(MaintenanceProject)
        .where(MaintenanceProject.project_id == project_id)
        .with_for_update()
    )
    if project is None:
        return None
    exported_revision = workbook_state.revision
    exported_data_version = workbook_state.data_version
    contracts = ec._contracts(db, project_id)
    current_contracts = _current_contracts(db, project_id)
    wanted = tuple(sheets or V2_ALL_SHEETS[:-2])
    unknown = [name for name in wanted if name not in V2_ALL_SHEETS[:-2]]
    if unknown:
        raise WorkbookError("unsupported_sheet", f"不支持的 V2 工作表：{'、'.join(unknown)}")
    lines = (_assigned_lines(db, project_id=project_id, window=None, export_order=True)
             if V2_SHEET_OVERVIEW in wanted or V2_SHEET_PARTS in wanted else [])
    wb = SafeTextWorkbook()
    wb.remove(wb.active)
    base_hash_maps: dict[str, dict[str, str]] = {}
    if V2_SHEET_OVERVIEW in wanted:
        _v2_build_overview(wb, project, contracts, db, lines)
    if V2_SHEET_PLAN in wanted:
        _v2_build_plan(wb, db, project_id, current_contracts)
    if V2_SHEET_PARTS in wanted:
        base_hash_maps["parts"] = _v2_build_parts(wb, db, project_id, lines)
    if V2_SHEET_EXPENSE in wanted:
        base_hash_maps["expense"] = _v2_build_expense(
            wb, db, project_id, contracts, project=project)
    if V2_SHEET_RECEIPTS in wanted:
        base_hash_maps["receipt"] = _v2_build_receipts(
            wb, db, project_id, current_contracts)
    if V2_SHEET_SITE in wanted:
        base_hash_maps["site"] = site_builder(wb, db, project_id)
    receipt_ledger_hash = (_v2_build_return_ledger(wb, db, project_id)
                           if V2_SHEET_SITE in wanted else None)
    _v2_build_dictionary(wb)
    _v2_build_usage(wb)
    meta_rows = [
        ("protocol_id", V2_PROTOCOL_ID), ("template_version", V2_TEMPLATE_VERSION),
        ("project_id", project_id), ("export_id", str(uuid4())),
        ("exported_at", datetime.now(timezone.utc).isoformat()),
        ("included_sheets", ",".join(wanted)),
        ("workbook_revision", str(exported_revision)),
        ("workbook_data_version", exported_data_version),
    ]
    if receipt_ledger_hash is not None:
        meta_rows.append(("receipt_ledger_hash", receipt_ledger_hash))
    if V2_SHEET_OVERVIEW in wanted:
        editable_contracts = _v2_editable_contracts(db, project_id, contracts)
        card = _canonical_contract_read_model(db, project_id)
        exported_total = card["amount_inc_tax"]
        meta_rows.extend([
            ("project_note_baseline", json.dumps(project.project_note, ensure_ascii=False)),
            ("project_note_version", str(project.version)),
            ("contract_total_exported",
             "" if exported_total is None else str(exported_total)),
            ("contract_editable",
             "true" if len(editable_contracts) == 1 else "false"),
        ])
        if len(editable_contracts) == 1:
            editable_contract = editable_contracts[0]
            meta_rows.extend([
                ("contract_edit_id", editable_contract.project_contract_id),
                ("contract_edit_version", str(editable_contract.version)),
            ])
    if V2_SHEET_PLAN in wanted:
        from app.models.maintenance_manager import MaintenanceCollectionMilestone

        plan_ids = db.scalars(select(MaintenanceCollectionMilestone.milestone_id).where(
            MaintenanceCollectionMilestone.project_id == project_id,
            MaintenanceCollectionMilestone.is_active.is_(True),
            MaintenanceCollectionMilestone.project_contract_id.in_(
                [contract.project_contract_id for contract in current_contracts]
            ),
        )).all()
        meta_rows.append(("plan_row_ids", _encode_row_ids(plan_ids)))
    if V2_SHEET_PARTS in wanted:
        meta_rows.append(("parts_row_ids",
                          _encode_row_ids([ln.id for ln, _o, _p in lines])))
        meta_rows.append(("parts_base_hashes",
                          _encode_base_hashes(base_hash_maps.get("parts", {}))))
    if V2_SHEET_EXPENSE in wanted:
        meta_rows.append(("expense_row_ids",
                          _encode_row_ids(_expected_expense_ids(db, project_id))))
        meta_rows.append(("expense_base_hashes",
                          _encode_base_hashes(base_hash_maps.get("expense", {}))))
    if V2_SHEET_RECEIPTS in wanted:
        receipt_ids = db.scalars(
            select(MaintenanceCollectionSnapshot.collection_id).where(
                MaintenanceCollectionSnapshot.project_id == project_id,
                MaintenanceCollectionSnapshot.status == "confirmed",
            )
        ).all()
        meta_rows.append(("receipt_row_ids", _encode_row_ids(receipt_ids)))
        meta_rows.append(("receipt_base_hashes",
                          _encode_base_hashes(base_hash_maps.get("receipt", {}))))
    if V2_SHEET_SITE in wanted:
        if V2_SHEET_PARTS in wanted:
            meta_rows.append(("site_demand_link_snapshot", "1"))
        site_line_ids = db.scalars(
            select(MaintenanceSiteIssueLine.issue_line_id)
            .join(MaintenanceSiteIssue,
                  MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id)
            .where(MaintenanceSiteIssue.project_id == project_id,
                   MaintenanceSiteIssueLine.is_active.is_(True))
            .order_by(MaintenanceSiteIssue.issue_date, MaintenanceSiteIssueLine.line_no)
        ).all()
        meta_rows.append(("site_row_ids", _encode_row_ids(site_line_ids)))
        meta_rows.append(("site_base_hashes",
                          _encode_base_hashes(base_hash_maps.get("site", {}))))
    meta = wb.create_sheet(V2_SHEET_META)
    for key, value in _v2_sign_meta_rows(meta_rows):
        meta.append([key, value])
    meta.sheet_state = "hidden"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
