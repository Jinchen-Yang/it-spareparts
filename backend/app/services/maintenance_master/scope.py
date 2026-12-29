"""导出身份与导入实体范围核验。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder, FProjectExpense
from app.models.maintenance_project_operations import (
    MaintenanceProjectExpenseAttribution,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_project_identity
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.contracts import _project_expenses


def _expected_expense_ids(db: Session, project_id: str) -> list[str]:
    # 与 _v2_build_expense 同口径：稳定 attribution + current/unshared XSDD。
    return [expense.raw_line_id for expense in _project_expenses(db, project_id)]


def _expected_part_ids(db: Session, project_id: str) -> set[int]:
    """Active 03 entities whose current assignment belongs to this project."""

    from app.services import maintenance_demands
    from app.services.query_filters import active_orders

    return set(db.scalars(active_orders(
        select(FMaintenanceLine.id)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(
            MaintenanceSourceOrderAssignment,
            (MaintenanceSourceOrderAssignment.source_order_id
             == FMaintenanceOrder.raw_order_id)
            & MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        .where(
            MaintenanceSourceOrderAssignment.project_id == project_id,
            FMaintenanceLine.is_active.is_(True),
            maintenance_demands.active_demand_condition(),
        ),
        FMaintenanceOrder,
    )).all())


def _expected_site_ids(db: Session, project_id: str) -> set[str]:
    """Active 06 entities whose owning issue belongs to this project.

    与 ``_v2_build_site`` 同一口径：行活跃且单头未作废。单头 void 的行不在
    实体范围内——它们既不导出，也不允许被上传改动（D-01）。
    """

    return set(db.scalars(
        select(MaintenanceSiteIssueLine.issue_line_id)
        .join(
            MaintenanceSiteIssue,
            MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id,
        )
        .where(
            MaintenanceSiteIssue.project_id == project_id,
            MaintenanceSiteIssue.normalized_status != "void",
            MaintenanceSiteIssueLine.is_active.is_(True),
        )
    ).all())


def _v2_assert_entity_scope(
    db: Session,
    *,
    project_id: str,
    part_ids: set[int] | None = None,
    site_ids: set[str] | None = None,
    expense_ids: set[str] | None = None,
    linked_sales_order_nos: set[str] | None = None,
    lock_rows: bool = False,
    lock_site_merge_scope: bool = False,
) -> set[str]:
    """Fail the complete workbook before a foreign fact can be mutated.

    Signed export metadata proves which rows the server exported, but it is not
    an authorization cache: ownership can change between export, validation,
    and apply.  Each boundary therefore rebuilds the three live project sets.
    """

    requested_parts = {int(value) for value in (part_ids or set())}
    requested_sites = {str(value) for value in (site_ids or set())}
    requested_expenses = {str(value) for value in (expense_ids or set())}
    requested_contract_nos = {
        str(value) for value in (linked_sales_order_nos or set()) if value
    }
    locked_project_xsdd_nos: set[str] = set()

    if lock_rows and (requested_parts or requested_contract_nos):
        # Canonical reassignment order: source order -> active assignment ->
        # detail line.  Include every WBDD referenced by a deferred XSDD
        # contract before locking *any* detail line, otherwise a plan-only
        # apply can invert the assignment writer's project->order lock order.
        line_edges = list(db.execute(
            select(FMaintenanceLine.id, FMaintenanceLine.order_id)
            .where(FMaintenanceLine.id.in_(requested_parts))
            .order_by(FMaintenanceLine.id)
        ).all()) if requested_parts else []
        order_ids = {int(order_id) for _line_id, order_id in line_edges}
        if requested_contract_nos:
            requested_xsdd_nos = {
                normalized
                for value in requested_contract_nos
                if (normalized := maintenance_project_identity.normalize_xsdd(value))
            }
            order_ids.update(db.scalars(
                select(FMaintenanceOrder.id).where(
                    FMaintenanceOrder.linked_sales_order_no.in_(
                        requested_contract_nos
                    )
                    | maintenance_project_identity.normalized_xsdd_sql(
                        FMaintenanceOrder.linked_sales_order_no
                    ).in_(requested_xsdd_nos)
                )
            ).all())
        locked_orders = list(db.scalars(
            select(FMaintenanceOrder)
            .where(FMaintenanceOrder.id.in_(sorted(order_ids)))
            .order_by(FMaintenanceOrder.raw_order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()) if order_ids else []
        source_ids = [order.raw_order_id for order in locked_orders]
        locked_assignments: list[MaintenanceSourceOrderAssignment] = []
        if source_ids:
            locked_assignments = list(db.scalars(
                select(MaintenanceSourceOrderAssignment)
                .where(
                    MaintenanceSourceOrderAssignment.source_order_id.in_(source_ids),
                    MaintenanceSourceOrderAssignment.is_active.is_(True),
                )
                .order_by(MaintenanceSourceOrderAssignment.source_order_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all())
        project_sources = {
            assignment.source_order_id
            for assignment in locked_assignments
            if assignment.project_id == project_id
        }
        locked_project_xsdd_nos = {
            str(order.linked_sales_order_no)
            for order in locked_orders
            if (
                order.raw_order_id in project_sources
                and order.linked_sales_order_no
            )
        }
        if requested_parts:
            locked_lines = list(db.scalars(
                select(FMaintenanceLine)
                .where(FMaintenanceLine.id.in_(requested_parts))
                .order_by(FMaintenanceLine.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all())
            if {line.id for line in locked_lines} != requested_parts:
                raise WorkbookError(
                    "line_not_in_project",
                    "工作簿包含已不存在、已作废或不属于本项目的备件事实，请重新下载",
                )

    foreign_parts = requested_parts - _expected_part_ids(db, project_id)
    if foreign_parts:
        raise WorkbookError(
            "line_not_in_project",
            "工作簿包含已不存在、已作废或不属于本项目的备件事实，请重新下载",
        )
    if lock_rows and (requested_sites or lock_site_merge_scope):
        # Site writers use parent issue -> child line.  Resolve the edge first,
        # lock parents in stable order, then lock children and re-read the live
        # join; reversing that order deadlocks with an issue-level writer.
        site_edges = list(db.execute(
            select(
                MaintenanceSiteIssueLine.issue_line_id,
                MaintenanceSiteIssueLine.issue_id,
            )
            .where(MaintenanceSiteIssueLine.issue_line_id.in_(requested_sites))
            .order_by(MaintenanceSiteIssueLine.issue_line_id)
        ).all())
        if {line_id for line_id, _issue_id in site_edges} != requested_sites:
            raise WorkbookError(
                "site_line_not_in_project",
                "工作簿包含已不存在、已作废或不属于本项目的领用事实，请重新下载",
            )
        parent_issue_ids = sorted({issue_id for _line_id, issue_id in site_edges})
        if lock_site_merge_scope:
            parent_issue_ids = sorted(db.scalars(select(MaintenanceSiteIssue.issue_id).where(
                MaintenanceSiteIssue.project_id == project_id,
            )))
        list(db.scalars(
            select(MaintenanceSiteIssue)
            .where(MaintenanceSiteIssue.issue_id.in_(parent_issue_ids))
            .order_by(MaintenanceSiteIssue.issue_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all())
        locked_site_lines = list(db.scalars(
            select(MaintenanceSiteIssueLine)
            .where(MaintenanceSiteIssueLine.issue_id.in_(parent_issue_ids)
                   if lock_site_merge_scope else MaintenanceSiteIssueLine.issue_line_id.in_(requested_sites))
            .order_by(MaintenanceSiteIssueLine.issue_line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all())
        if (
            not requested_sites.issubset({line.issue_line_id for line in locked_site_lines})
            or any(line.issue_id not in parent_issue_ids for line in locked_site_lines)
        ):
            raise WorkbookError(
                "site_line_not_in_project",
                "领用事实归属已变化，请重新下载当前项目总表",
            )

    foreign_sites = requested_sites - _expected_site_ids(db, project_id)
    if foreign_sites:
        raise WorkbookError(
            "site_line_not_in_project",
            "工作簿包含已不存在、已作废或不属于本项目的领用事实，请重新下载",
        )
    if lock_rows and requested_expenses:
        expense_keys = {f"bxd:{raw_line_id}" for raw_line_id in requested_expenses}
        locked_attributions = list(db.scalars(
            select(MaintenanceProjectExpenseAttribution)
            .where(
                MaintenanceProjectExpenseAttribution.expense_id.in_(expense_keys)
            )
            .order_by(MaintenanceProjectExpenseAttribution.expense_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all())
        if (
            {attribution.expense_id for attribution in locked_attributions}
            != expense_keys
            or any(
                attribution.project_id != project_id
                for attribution in locked_attributions
            )
        ):
            raise WorkbookError(
                "expense_not_in_project",
                "工作簿包含已不存在、已作废或不属于本项目的报销归因，请重新下载",
            )
        locked_expenses = list(db.scalars(
            select(FProjectExpense)
            .where(FProjectExpense.raw_line_id.in_(requested_expenses))
            .order_by(FProjectExpense.raw_line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all())
        if {expense.raw_line_id for expense in locked_expenses} != requested_expenses:
            raise WorkbookError(
                "expense_not_in_project",
                "工作簿包含已不存在、已作废或不属于本项目的报销事实，请重新下载",
            )
    expected_expenses = set(_expected_expense_ids(db, project_id))
    foreign_expenses = requested_expenses - expected_expenses
    if foreign_expenses:
        raise WorkbookError(
            "expense_not_in_project",
            "工作簿包含已不存在、已作废或不属于本项目的报销事实，请重新下载",
        )
    return locked_project_xsdd_nos
