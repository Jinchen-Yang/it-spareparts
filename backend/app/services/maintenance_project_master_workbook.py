"""项目总表兼容入口和 V2 整本事务。

V1、全项目备件行级表和 V2 各有独立的导出与验证路径。
V2 的五段写入都使用调用方传入的 Session，统一更新版本、写回执并提交。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.business_time import business_today as business_today
from app.config import get_settings as get_settings
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectContract
from app.security import UserContext
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_assigned_lines import assigned_lines_query as assigned_lines_query
from app.services.maintenance_expense_collection_workbook import (
    TAX_RATE as TAX_RATE,
    WorkbookError as WorkbookError,
)
from app.services.maintenance_master.audit import _write_audit as _write_audit
from app.services.maintenance_master.contracts import (
    _canonical_contract_read_model as _canonical_contract_read_model,
    _current_contract_by_no as _current_contract_by_no,
    _current_contracts as _current_contracts,
    project_sales_order_nos as project_sales_order_nos,
)
from app.services.maintenance_master.cost_writes import (
    _merge_manual_cost_to_line as _merge_manual_cost_to_line,
    _recompute_line_amounts as _recompute_line_amounts,
)
from app.services.maintenance_master.export import export_project
from app.services.maintenance_master.export_lines import _v2_build_parts as _v2_build_parts
from app.services.maintenance_master.export_reference import (
    _v2_build_return_ledger as _v2_build_return_ledger,
)
from app.services.maintenance_master.export_site import build_site_sheet
from app.services.maintenance_master.formatting import _is_example_row as _is_example_row
from app.services.maintenance_master.global_apply import apply_global_lines as apply_global_lines
from app.services.maintenance_master.layout import (
    ALL_SHEETS as ALL_SHEETS,
    EDITABLE_SHEETS as EDITABLE_SHEETS,
    GLOBAL_SHEET as GLOBAL_SHEET,
    PROTOCOL_VERSION as PROTOCOL_VERSION,
    SHEET_BASICS as SHEET_BASICS,
    SHEET_COLLECTION as SHEET_COLLECTION,
    SHEET_EXPENSE as SHEET_EXPENSE,
    SHEET_OVERVIEW as SHEET_OVERVIEW,
    SHEET_PARTS as SHEET_PARTS,
    SHEET_SITE as SHEET_SITE,
    V2_ALL_SHEETS as V2_ALL_SHEETS,
    V2_BASE_COLUMN as V2_BASE_COLUMN,
    V2_EDITABLE as V2_EDITABLE,
    V2_EXPENSE_BASE_FIELDS as V2_EXPENSE_BASE_FIELDS,
    V2_EXPENSE_HEADERS as V2_EXPENSE_HEADERS,
    V2_HEADER as V2_HEADER,
    V2_META_SIGNATURE_ALGORITHM as V2_META_SIGNATURE_ALGORITHM,
    V2_PART_BASE_FIELDS as V2_PART_BASE_FIELDS,
    V2_PART_EDITABLE as V2_PART_EDITABLE,
    V2_PART_HASH_COLUMNS as V2_PART_HASH_COLUMNS,
    V2_PART_HEADERS as V2_PART_HEADERS,
    V2_PLAN_HEADERS as V2_PLAN_HEADERS,
    V2_PROTOCOL_ID as V2_PROTOCOL_ID,
    V2_READONLY as V2_READONLY,
    V2_RECEIPT_BASE_FIELDS as V2_RECEIPT_BASE_FIELDS,
    V2_RECEIPT_HEADERS as V2_RECEIPT_HEADERS,
    V2_SHEET_DICTIONARY as V2_SHEET_DICTIONARY,
    V2_SHEET_EXPENSE as V2_SHEET_EXPENSE,
    V2_SHEET_META as V2_SHEET_META,
    V2_SHEET_OVERVIEW as V2_SHEET_OVERVIEW,
    V2_SHEET_PLAN as V2_SHEET_PLAN,
    V2_SHEET_RECEIPTS as V2_SHEET_RECEIPTS,
    V2_SHEET_RETURN_LEDGER as V2_SHEET_RETURN_LEDGER,
    V2_SHEET_SITE as V2_SHEET_SITE,
    V2_SHEET_USAGE as V2_SHEET_USAGE,
    V2_SITE_ADDRESS_GUARD_FIELDS as V2_SITE_ADDRESS_GUARD_FIELDS,
    V2_SITE_BASE_FIELDS as V2_SITE_BASE_FIELDS,
    V2_SITE_HEADERS as V2_SITE_HEADERS,
    V2_TEMPLATE_VERSION as V2_TEMPLATE_VERSION,
    V2_TITLE as V2_TITLE,
    _GLOBAL_HEADERS as _GLOBAL_HEADERS,
    _PARTS_HEADERS as _PARTS_HEADERS,
)
from app.services.maintenance_master.legacy_apply import (
    apply as apply,
    validate as validate,
    validate_global as validate_global,
)
from app.services.maintenance_master.legacy_export import (
    build_global_lines as build_global_lines,
    build_project_master as build_project_master,
)
from app.services.maintenance_master.legacy_locks import _lock_global_refill_rows as _lock_global_refill_rows
from app.services.maintenance_master.legacy_parse import _decimal as _decimal
from app.services.maintenance_master.locking import lock_project, lock_targets
from app.services.maintenance_master.metadata import (
    _v2_meta as _v2_meta,
    _v2_metadata_signature as _v2_metadata_signature,
    _v2_sign_meta_rows as _v2_sign_meta_rows,
)
from app.services.maintenance_master.plans import (
    ContractAmountChange as ContractAmountChange,
    CostRefill as CostRefill,
    MasterPlan as MasterPlan,
    MasterV2Plan as MasterV2Plan,
    ProjectNoteChange as ProjectNoteChange,
    SiteReturnFlag as SiteReturnFlag,
    SourceOrderAssignmentChange as SourceOrderAssignmentChange,
    V2MilestoneChange as V2MilestoneChange,
    V2RowGuard as V2RowGuard,
)
from app.services.maintenance_master.receipts import (
    _v2_apply_operation_key as _v2_apply_operation_key,
    _v2_apply_result,
    _v2_stored_apply_result,
    get_project_master_v2_replay as get_project_master_v2_replay,
    lock_apply_receipt,
    site_issue_merge_token as site_issue_merge_token,
    store_apply_receipt,
    verify_site_issue_merge_token as verify_site_issue_merge_token,
)
from app.services.maintenance_master.scope import _expected_site_ids as _expected_site_ids
from app.services.maintenance_master.site_numbers import (
    _v2_allocate_site_display_no as _v2_allocate_site_display_no,
    _v2_duplicate_issue_no,
)
from app.services.maintenance_master.validation import (
    validate_project_master_v2 as validate_project_master_v2,
)
from app.services.maintenance_master.values import (
    _assigned_lines as _assigned_lines,
    _exact_part_for_pn as _exact_part_for_pn,
    _line_cost_evidence as _line_cost_evidence,
    resolve_range as resolve_range,
)
from app.services.maintenance_master.write_contracts import (
    _ensure_contract_for_xsdd_apply,
    apply_contracts,
)
from app.services.maintenance_master.write_demands import _apply_v2_demand_costs
from app.services.maintenance_master.write_finance import (
    _apply_v2_expenses_and_receipts,
    _apply_v2_milestones,
)
from app.services.maintenance_master.write_project import apply_assignments, apply_project_note
from app.services.maintenance_master.write_site import _apply_v2_site_issues
from app.services.maintenance_workbook_part_actuals import (
    V2_PART_ACTUAL_COLUMNS as V2_PART_ACTUAL_COLUMNS,
    V2_PART_ACTUAL_HASH as V2_PART_ACTUAL_HASH,
    V2_SHEET_PARTS as V2_SHEET_PARTS,
)
from app.services.maintenance_workbook_v2_values import (
    _V2_ROW_BASE_DOMAIN as _V2_ROW_BASE_DOMAIN,
    _cell as _cell,
    _parse_v2_row_base_token as _parse_v2_row_base_token,
    _v2_date as _v2_date,
    _v2_decimal as _v2_decimal,
    _v2_hash as _v2_hash,
    _v2_hash_value as _v2_hash_value,
    _v2_row_base_hash as _v2_row_base_hash,
    _v2_row_base_token as _v2_row_base_token,
)

logger = logging.getLogger(__name__)


def _v2_build_site(wb, db, project_id: str) -> dict[str, str]:
    # 兼容旧模板时，列顺序和地址签名字段必须成对切换。
    return build_site_sheet(
        wb, db, project_id, headers=V2_SITE_HEADERS, guard_fields=V2_SITE_ADDRESS_GUARD_FIELDS,
    )


def build_project_master_v2(
    db: Session,
    *,
    project_id: str,
    sheets: tuple[str, ...] | None = None,
) -> bytes | None:
    return export_project(db, project_id=project_id, sheets=sheets, site_builder=_v2_build_site)


def _apply_v2_contracts(
    db: Session, plan: MasterV2Plan, *, project: MaintenanceProject,
    plan_contract_nos: set[str], prelock_void_contract_nos: set[str],
    assigned_xsdd_nos: set[str], operated_by: str, audit_reason: str,
) -> tuple[dict[str, MaintenanceProjectContract], tuple[ec.CollectionOp, ...], bool]:
    return apply_contracts(
        db, plan, project=project, plan_contract_nos=plan_contract_nos,
        prelock_void_contract_nos=prelock_void_contract_nos,
        assigned_xsdd_nos=assigned_xsdd_nos, operated_by=operated_by, audit_reason=audit_reason,
        ensure_contract=_ensure_contract_for_xsdd_apply,
    )


def apply_project_master_v2(
    db: Session,
    plan: MasterV2Plan,
    *,
    operated_by: str,
    import_batch_id: str,
    user_ctx: UserContext | None = None,
    reauthorize: Callable[[], UserContext] | None = None,
    reauthorize_before_commit: Callable[[], UserContext] | None = None,
) -> dict:
    # 本服务拥有整本事务及 commit；所有写入/flush（含下游原语与回执）
    # 的约束失败都必须回滚，不能把 failed Session 或数据库 500 留给调用方。
    try:
        return _apply_project_master_v2(
            db, plan, operated_by=operated_by, import_batch_id=import_batch_id,
            user_ctx=user_ctx, reauthorize=reauthorize,
            reauthorize_before_commit=reauthorize_before_commit,
        )
    except IntegrityError as exc:
        db.rollback()
        logger.warning("项目总表应用发生数据库约束冲突，整本已回滚", exc_info=True)
        diag = getattr(exc.orig, "diag", None)
        constraint = getattr(diag, "constraint_name", None)
        if constraint == "uq_maintenance_site_issue_project_no":
            # 只把本计划已有的单号带给用户，不透出数据库 SQL/参数。
            detail = getattr(diag, "message_detail", "") or ""
            matching = [flag for flag in plan.site_flags
                        if flag.issue_no and f", {flag.issue_no})" in detail]
            if matching:
                raise _v2_duplicate_issue_no(matching[0].issue_no, matching) from exc
            raise WorkbookError(
                "duplicate_issue_no",
                "领用单号与本项目其他领用单重复，本次上传未写入任何数据；"
                "请核对单号或重新下载总表后重试",
            ) from exc
        raise WorkbookError(
            "apply_conflict",
            "应用项目总表时数据发生冲突，本次上传未写入任何数据；请重新下载总表后重试",
        ) from exc


def _apply_project_master_v2(
    db: Session,
    plan: MasterV2Plan,
    *,
    operated_by: str,
    import_batch_id: str,
    user_ctx: UserContext | None = None,
    reauthorize: Callable[[], UserContext] | None = None,
    reauthorize_before_commit: Callable[[], UserContext] | None = None,
) -> dict:
    # 可信内部调用可省略回调；HTTP 06 修改由调用者提供当前授权核验。
    # All mutations deliberately happen on this one Session transaction.
    apply_operation_key = _v2_apply_operation_key(plan, operated_by)
    if apply_operation_key is not None:
        # The caller creates a fresh request UUID for every HTTP attempt.  A
        # deterministic server batch identity makes an ACK-loss replay return
        # the same observable result and keeps downstream import references
        # stable as well.
        import_batch_id = (
            "v2-" + hashlib.sha256(
                apply_operation_key.encode("utf-8")
            ).hexdigest()[:36]
        )
    audit_reason = f"项目总表应用 {import_batch_id[:8]}"
    from app.services import maintenance_project_operations as operations

    locked = lock_project(db, plan)
    workbook_states = locked.states
    workbook_state = workbook_states[plan.project_id]
    project = locked.project
    if apply_operation_key is not None:
        receipt = lock_apply_receipt(db, plan, apply_operation_key, operated_by)
        if receipt is not None:
            if reauthorize is not None:
                reauthorize()
            stored_result = _v2_stored_apply_result(db, receipt)
            db.commit()
            if stored_result is not None:
                return stored_result[0]
            return _v2_apply_result(
                plan,
                operated_by=operated_by,
                import_batch_id=import_batch_id,
                replayed=True,
            )  # replay：以原回执语义返回，冲突字段为空

    revision_drift, assigned_xsdd_nos, requested_headers = lock_targets(db, plan, locked)
    if reauthorize is not None:
        # 事实和合单锁已取得，在整本首次写入前重读当前资格。
        user_ctx = reauthorize()
    apply_project_note(db, plan, operated_by=operated_by, audit_reason=audit_reason)
    current_contract_by_no, receipt_ops, contracts_changed = _apply_v2_contracts(
        db, plan, project=project, plan_contract_nos=locked.contract_nos,
        prelock_void_contract_nos=locked.void_contract_nos,
        assigned_xsdd_nos=assigned_xsdd_nos, operated_by=operated_by, audit_reason=audit_reason,
    )
    assignment_changed = apply_assignments(
        db, plan, operated_by=operated_by, user_ctx=user_ctx,
        workbook_states=workbook_states, import_batch_id=import_batch_id,
    )
    demand_costs_changed = _apply_v2_demand_costs(
        db, plan, workbook_states=workbook_states, apply_operation_key=apply_operation_key,
        operated_by=operated_by, import_batch_id=import_batch_id, audit_reason=audit_reason,
    )
    site_issues_changed = _apply_v2_site_issues(
        db, plan, project=project, requested_headers=requested_headers, revision_drift=revision_drift,
        operated_by=operated_by, import_batch_id=import_batch_id, audit_reason=audit_reason,
    )
    receipt_voided_rows, expenses_and_receipts_changed = _apply_v2_expenses_and_receipts(
        db, plan, receipt_ops=receipt_ops, workbook_state=workbook_state,
        operated_by=operated_by, import_batch_id=import_batch_id, audit_reason=audit_reason,
    )
    milestones_changed = _apply_v2_milestones(
        db, plan, current_contract_by_no=current_contract_by_no,
        operated_by=operated_by, audit_reason=audit_reason,
    )

    if (
        contracts_changed or assignment_changed or demand_costs_changed
        or site_issues_changed or expenses_and_receipts_changed or milestones_changed
    ):
        # One successful workbook transaction invalidates every older V3/data
        # version exactly once, regardless of how many sheets it changed.
        operations.bump_locked_workbook_revision(db, state=workbook_state)
    result = _v2_apply_result(
        plan,
        operated_by=operated_by,
        import_batch_id=import_batch_id,
        replayed=False,
        revision_drift=revision_drift,
    )
    result["voided_rows"].extend(receipt_voided_rows)
    result["warnings"].extend(item["message"] for item in receipt_voided_rows)
    if apply_operation_key is not None:
        store_apply_receipt(
            db, plan, apply_operation_key=apply_operation_key, result=result,
            operated_by=operated_by, audit_reason=audit_reason,
        )
    # 等全部 sheet 和回执完成写入后才可锁账号，避免阻塞等待期间的撤权。
    # 既有领用工作簿沿用同一回调。任一复核拒绝都由外层回滚整本。
    final_check = reauthorize_before_commit or reauthorize
    if final_check is not None:
        db.flush()
        final_check()
    db.commit()
    return result
