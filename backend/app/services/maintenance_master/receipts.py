"""总表操作幂等键、合单确认、回执和重放。"""

from __future__ import annotations

import hashlib
import hmac
from copy import deepcopy

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit,
    MaintenanceProjectWorkbookOperation,
)
from app.services import maintenance_site_issue_merge as site_merges
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import V2_PROTOCOL_ID, V2_TEMPLATE_VERSION
from app.services.maintenance_master.plans import MasterV2Plan


def _v2_apply_operation_key(plan: MasterV2Plan, operated_by: str) -> str | None:
    if not plan.export_id or not plan.file_sha256:
        return None
    identity = "|".join([
        plan.project_id, plan.export_id, plan.file_sha256, operated_by,
    ])
    return "master-v2:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def site_issue_merge_token(plan: MasterV2Plan, operated_by: str) -> str:
    """绑定可见预检，不能用 apply 再解析的新计划替代用户确认过的计划。"""
    key_id, key = get_settings().maintenance_manifest_signing_material()
    payload = site_merges.digest({"project_id": plan.project_id, "file_sha256": plan.file_sha256,
                                 "operated_by": operated_by, "merges": plan.site_issue_merges})
    signature = hmac.new(key, b"ITDATA_SITE_MERGE_PREVIEW_V1\0" + payload.encode(), hashlib.sha256).hexdigest()
    return f"{key_id}.{signature}"


def verify_site_issue_merge_token(plan: MasterV2Plan, operated_by: str, token: str | None):
    if not plan.site_issue_merges and not token:
        return
    if not token or not hmac.compare_digest(token.encode("utf-8"), site_issue_merge_token(plan, operated_by).encode("ascii")):
        raise WorkbookError("stale_site_issue_merge",
            "领用单合并计划已变化或缺少预检确认，本次未写入；请重新校验并核对合并明细后再应用")


def _v2_apply_result(
    plan: MasterV2Plan,
    *,
    operated_by: str,
    import_batch_id: str,
    replayed: bool,
    revision_drift: bool = False,
) -> dict:
    return {
        "applied_by": operated_by,
        "import_batch_id": import_batch_id,
        "protocol_id": V2_PROTOCOL_ID,
        "template_version": V2_TEMPLATE_VERSION,
        "project_id": plan.project_id,
        "sheets": list(plan.sheets),
        **plan.summary,
        "summary": plan.summary,
        "site_issue_merge_count": len(plan.site_issue_merges),
        "site_issue_merges": [dict(item) for item in plan.site_issue_merges],
        "will_void_rows": [dict(row) for row in plan.will_void_rows],
        "changes": [dict(item) for item in plan.field_changes],
        "conflicts": [dict(item) for item in plan.conflicts],
        "overridden": [dict(item) for item in plan.overridden],
        "force_takeover": plan.force_takeover,
        "revision_drift": revision_drift,
        "warnings": list(plan.warnings),
        "voided_rows": [dict(item) for item in plan.voided_rows],
        "replayed": replayed,
    }


def _v2_stored_apply_result(
    db: Session, receipt: MaintenanceProjectWorkbookOperation,
) -> tuple[dict, bool] | None:
    # The command evidence is append-only. Pin its transaction timestamp as
    # well as its identity to use the existing project/time audit index.
    audits = list(db.scalars(select(MaintenanceProjectOperationAudit).where(
        MaintenanceProjectOperationAudit.project_id == receipt.project_id,
        MaintenanceProjectOperationAudit.operated_at == receipt.created_at,
        MaintenanceProjectOperationAudit.entity_type == "master_workbook_operation",
        MaintenanceProjectOperationAudit.entity_id == str(receipt.id),
        MaintenanceProjectOperationAudit.action == "apply_completed",
    )))
    if not audits:
        # Historical operations did not save the response. Do not manufacture
        # a supposedly original receipt from today's facts or backfill history.
        return None
    envelope = audits[0].after_json
    if not isinstance(envelope, dict):
        raise WorkbookError("idempotency_conflict", "工作簿原回执格式无效")
    response = envelope.get("response")
    requires_amount = envelope.get("requires_contract_amount_manage")
    if (
        len(audits) != 1
        or audits[0].operated_by != receipt.operated_by
        or envelope.get("schema") != "master_v2_apply_receipt_v1"
        or envelope.get("operation_key") != receipt.operation_key
        or not isinstance(requires_amount, bool)
        or not isinstance(response, dict)
        or response.get("project_id") != receipt.project_id
        or response.get("applied_by") != receipt.operated_by
        or response.get("replayed") is not False
    ):
        raise WorkbookError("idempotency_conflict", "工作簿原回执与应用身份不一致")
    return {**deepcopy(response), "replayed": True}, requires_amount


def get_project_master_v2_replay(
    db: Session, *, project_id: str, file_sha256: str, operated_by: str,
) -> tuple[dict, bool] | None:
    """Read a completed upload before merging it against current facts.

    The HTTP caller must first enforce its current identity/project/upload
    permissions, and recheck amount permission when the returned flag is true.
    Exact bytes are bound to the original successful validation by SHA-256;
    an in-flight first apply remains invisible and follows the normal locks.
    This read neither locks nor commits and never exposes another operator's
    receipt. Operations predating stored responses retain their old path.
    """
    receipts = list(db.scalars(select(MaintenanceProjectWorkbookOperation).where(
        MaintenanceProjectWorkbookOperation.project_id == project_id,
        MaintenanceProjectWorkbookOperation.file_sha256 == file_sha256,
        MaintenanceProjectWorkbookOperation.operated_by == operated_by,
        MaintenanceProjectWorkbookOperation.operation_type == "file_apply",
    )))
    if not receipts:
        return None
    if len(receipts) != 1 or receipts[0].payload_hash != file_sha256:
        raise WorkbookError("idempotency_conflict", "工作簿应用回执与当前请求不一致")
    return _v2_stored_apply_result(db, receipts[0])


def lock_apply_receipt(
    db: Session, plan: MasterV2Plan, apply_operation_key: str, operated_by: str,
) -> MaintenanceProjectWorkbookOperation | None:
    # SELECT ... FOR UPDATE cannot lock an absent unique key.  Serialize
    # the deterministic receipt identity first so concurrent first applies
    # become writer + replay instead of two writers racing at commit.
    db.execute(select(func.pg_advisory_xact_lock(
        func.hashtextextended(
            f"maintenance-master-v2-apply:{apply_operation_key}", 0
        )
    )))
    receipt = db.scalar(
        select(MaintenanceProjectWorkbookOperation)
        .where(
            MaintenanceProjectWorkbookOperation.operation_key
            == apply_operation_key
        )
        .with_for_update()
    )
    if receipt is not None:
        if (
            receipt.project_id != plan.project_id
            or receipt.export_id != plan.export_id
            or receipt.file_sha256 != plan.file_sha256
            or receipt.payload_hash != plan.file_sha256
            or receipt.operated_by != operated_by
            or receipt.operation_type != "file_apply"
        ):
            raise WorkbookError(
                "idempotency_conflict",
                "工作簿应用回执与当前请求不一致，请重新下载",
            )
    return receipt


def store_apply_receipt(
    db: Session, plan: MasterV2Plan, *, apply_operation_key: str, result: dict,
    operated_by: str, audit_reason: str,
) -> None:
    receipt = MaintenanceProjectWorkbookOperation(
        project_id=plan.project_id,
        export_id=plan.export_id,
        file_sha256=plan.file_sha256,
        operation_key=apply_operation_key,
        payload_hash=plan.file_sha256,
        operation_type="file_apply",
        operated_by=operated_by,
    )
    db.add(receipt)
    db.flush()
    db.add(MaintenanceProjectOperationAudit(
        project_id=plan.project_id,
        entity_type="master_workbook_operation",
        entity_id=str(receipt.id),
        action="apply_completed",
        before_json=None,
        after_json={
            "schema": "master_v2_apply_receipt_v1",
            "operation_key": apply_operation_key,
            "response": deepcopy(result),
            "requires_contract_amount_manage": plan.contract_amount_change is not None,
        },
        reason=audit_reason,
        operated_by=operated_by,
        operated_at=receipt.created_at,
    ))
