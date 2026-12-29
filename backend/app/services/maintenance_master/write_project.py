"""复用项目备注命令和来源归属批量命令。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.security import UserContext
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.plans import MasterV2Plan


def apply_project_note(
    db: Session, plan: MasterV2Plan, *, operated_by: str, audit_reason: str,
) -> None:
    if plan.project_note_change is not None:
        from app.services import maintenance_project_catalog as catalog

        change = plan.project_note_change
        try:
            # Reuse the page command before any other workbook mutations: it
            # refreshes preloaded ORM state and performs version/audit/bump.
            catalog.update_project(
                db, project_id=plan.project_id, version=change.base_version,
                updates={"project_note": change.value}, reason=audit_reason,
                operated_by=operated_by,
            )
        except catalog.MaintenanceProjectCatalogConflict as exc:
            raise WorkbookError(
                "stale_project_note",
                "项目备注所依据的项目版本已被他人修改，本次上传未写入任何数据；"
                "请保留文件草稿，重新下载项目总表核对后再上传。",
            ) from exc
        except catalog.MaintenanceProjectCatalogError as exc:
            raise WorkbookError("invalid_project_note", str(exc)) from exc


def apply_assignments(
    db: Session, plan: MasterV2Plan, *, operated_by: str, user_ctx: UserContext | None,
    workbook_states: dict[str, MaintenanceProjectWorkbookState], import_batch_id: str,
) -> bool:
    assignment_changed = False
    if plan.assignment_changes:
        if user_ctx is None:
            raise WorkbookError(
                "assignment_permission_denied",
                "本次回传包含 WBDD 项目归属更正，缺少可审计的登录身份")
        from app.services import maintenance_source_assignments as source_assignments

        assignment_changed_project_ids: set[str] = set()
        try:
            source_assignments.assign_source_orders(
                db,
                project_id=plan.project_id,
                items=[{
                    "source_order_id": change.source_order_id,
                    "expected_assignment_id": change.expected_assignment_id,
                    "expected_version": change.expected_version,
                } for change in plan.assignment_changes],
                reason=f"项目总表人工认证更正 WBDD 归属（{import_batch_id[:8]}）",
                operated_by=operated_by,
                user_ctx=user_ctx,
                _prelocked_states=workbook_states,
                _changed_project_ids=assignment_changed_project_ids,
            )
            assignment_changed = bool(assignment_changed_project_ids)
        except source_assignments.SourceAssignmentConflict as exc:
            raise WorkbookError("stale_assignment", str(exc)) from exc
        except source_assignments.SourceAssignmentPermissionError as exc:
            raise WorkbookError("assignment_permission_denied", str(exc)) from exc
        except source_assignments.SourceAssignmentError as exc:
            raise WorkbookError("assignment_invalid", str(exc)) from exc
    return assignment_changed
