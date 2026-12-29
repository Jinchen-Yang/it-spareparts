"""项目备注和合同总额的变更意图。"""

from __future__ import annotations

import hashlib
import io
import json

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance_project import MaintenanceProjectContract
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookOperation
from app.security import UserContext
from app.services.excel_text_safety import has_illegal_excel_upload_text
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import _v2_editable_contracts
from app.services.maintenance_master.layout import V2_SHEET_OVERVIEW
from app.services.maintenance_master.merge import _V2MergeContext
from app.services.maintenance_master.plans import (
    ContractAmountChange,
    MasterV2Plan,
    ProjectNoteChange,
)
from app.services.maintenance_master.receipts import _v2_apply_operation_key
from app.services.maintenance_workbook_v2_values import _v2_decimal


def _v2_parse_project_note(
    *, data: bytes, meta: dict[str, str],
) -> ProjectNoteChange | None:
    # Old signed workbooks carry no note intent. In particular, missing rows
    # must never clear a note saved through the page since that export.
    if "project_note_baseline" not in meta and "project_note_version" not in meta:
        return None
    try:
        baseline = json.loads(meta["project_note_baseline"])
        version = int(meta["project_note_version"])
        if version < 1 or (baseline is not None and not isinstance(baseline, str)):
            raise ValueError("invalid note baseline")
    except (KeyError, ValueError, TypeError) as exc:
        raise WorkbookError("template_version_mismatch", "项目备注基线无效，请重新下载项目总表") from exc
    # Other sheets retain their existing data_only parsing. For this editable
    # text field inspect the original cell: an uncached formula looks blank
    # under data_only=True and must not silently clear the saved note.
    raw_wb = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        rows = [row for row in raw_wb[V2_SHEET_OVERVIEW].iter_rows(max_col=2)
                if str(row[0].value or "").strip() == "项目备注"]
        if len(rows) != 1:
            raise WorkbookError("invalid_project_note", "01_项目概览必须保留唯一的“项目备注”行，请重新下载")
        cell = rows[0][1]
        value = cell.value
        if cell.data_type == "f" or (value is not None and not isinstance(value, str)):
            raise WorkbookError("invalid_project_note", "项目备注请填写纯文本，不能使用公式或其他类型")
        if value is not None and len(value) > 500:
            raise WorkbookError("invalid_project_note", "项目备注最多 500 个字符，请缩短后重新上传（不会自动截断）")
        if has_illegal_excel_upload_text(value):
            raise WorkbookError("invalid_project_note", "项目备注含不可见控制字符，请删除后重新上传")
        cleaned = (value.strip() or None) if value is not None else None
    finally:
        raw_wb.close()
    if cleaned == baseline:
        return None
    # Do not compare live state here: an ACK-loss replay must reach the
    # existing same-actor receipt before the locked master CAS is attempted.
    return ProjectNoteChange(base_version=version, before=baseline, value=cleaned)


def _v2_parse_contract_amount(
    db: Session,
    *,
    project_id: str,
    ws,
    meta: dict[str, str],
    confirmed_note_replay: bool = False,
) -> ContractAmountChange | None:
    """解析 01 中的项目合同总额；只有唯一生效合同行可无歧义写回。"""

    raw_value = None
    found = False
    for row in ws.iter_rows(min_row=1, max_col=2, values_only=True):
        if str(row[0] or "").strip() == "合同总额（含税）":
            raw_value = row[1]
            found = True
            break
    if not found:
        raise WorkbookError("missing_contract_total", "01_项目概览缺少合同总额（含税）行，请重新下载")

    exported_text = str(meta.get("contract_total_exported", "")).strip()
    raw_text = "" if raw_value is None else str(raw_value).strip()
    if raw_text in {"", "—"} and exported_text == "":
        return None
    if raw_text in {"", "—"}:
        raise WorkbookError("missing_contract_total", "合同总额（含税）不能清空")
    amount = _v2_decimal(raw_value, row_no=1, label="合同总额（含税）", required=True)
    exported = (
        _v2_decimal(exported_text, row_no=1, label="导出合同总额（含税）", required=True)
        if exported_text else None
    )
    if amount == exported:
        return None

    if meta.get("contract_editable") != "true":
        raise WorkbookError(
            "contract_total_ambiguous",
            "当前项目没有唯一的生效计入合同：不能把项目总额暗中分摊或写入未知合同。"
            "请先在项目合同中完成挂靠；多合同项目请逐合同修改。",
        )
    contract_id = meta.get("contract_edit_id", "")
    try:
        base_version = int(meta.get("contract_edit_version", ""))
    except ValueError as exc:
        raise WorkbookError("template_version_mismatch", "合同版本元数据无效，请重新下载") from exc
    contracts = list(db.scalars(
        select(MaintenanceProjectContract)
        .where(MaintenanceProjectContract.project_id == project_id)
        .order_by(MaintenanceProjectContract.project_contract_id)
    ))
    editable_contracts = _v2_editable_contracts(db, project_id, contracts)
    if len(editable_contracts) != 1:
        raise WorkbookError(
            "contract_total_ambiguous",
            "当前项目已不再只有一条生效计入合同，请重新下载后按最新合同关系处理",
        )
    contract = editable_contracts[0]
    if contract.project_contract_id != contract_id:
        raise WorkbookError("contract_not_found", "合同关系已不存在或不属于当前项目，请重新下载")
    if contract.version != base_version and not confirmed_note_replay:
        raise WorkbookError(
            "stale_contract",
            f"合同金额已被他人更新（当前版本 {contract.version}），请重新下载后再改",
        )
    return ContractAmountChange(
        project_contract_id=contract.project_contract_id,
        base_version=base_version,
        before_amount_inc_tax=contract.amount_inc_tax,
        amount_inc_tax=amount,
    )


def overview_changes(
    db: Session, *, project_id: str, data: bytes, meta: dict[str, str],
    included: tuple[str, ...], ws, user_ctx: UserContext | None, merge: _V2MergeContext,
) -> tuple[ProjectNoteChange | None, ContractAmountChange | None]:
    project_note_change = _v2_parse_project_note(data=data, meta=meta)
    confirmed_note_replay = False
    if project_note_change is not None:
        merge.changes.append({
            "sheet": V2_SHEET_OVERVIEW, "row": "项目备注", "field": "项目备注",
            "entity_id": project_id, "old": project_note_change.before or "",
            "new": project_note_change.value or "",
        })
        # A successful mixed note/contract file must reach the existing
        # apply receipt on ACK-loss retry. Only that same actor's exact
        # signed file may bypass the *preview* contract version check;
        # apply still verifies its locked receipt or performs every CAS.
        if user_ctx is not None and user_ctx.is_authenticated and user_ctx.user_id:
            file_sha256 = hashlib.sha256(data).hexdigest()
            key = _v2_apply_operation_key(MasterV2Plan(
                project_id=project_id, sheets=included,
                export_id=meta["export_id"], file_sha256=file_sha256,
            ), user_ctx.user_id)
            confirmed_note_replay = db.scalar(select(
                MaintenanceProjectWorkbookOperation.operation_key,
            ).where(
                MaintenanceProjectWorkbookOperation.operation_key == key,
                MaintenanceProjectWorkbookOperation.project_id == project_id,
                MaintenanceProjectWorkbookOperation.export_id == meta["export_id"],
                MaintenanceProjectWorkbookOperation.file_sha256 == file_sha256,
                MaintenanceProjectWorkbookOperation.payload_hash == file_sha256,
                MaintenanceProjectWorkbookOperation.operated_by == user_ctx.user_id,
                MaintenanceProjectWorkbookOperation.operation_type == "file_apply",
            )) is not None
    contract_amount_change = _v2_parse_contract_amount(
        db,
        project_id=project_id,
        ws=ws,
        meta=meta,
        confirmed_note_replay=confirmed_note_replay,
    )
    return project_note_change, contract_amount_change
