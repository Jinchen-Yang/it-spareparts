"""销售单归属、当前合同与可写范围。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import FMaintenanceOrder, FProjectExpense
from app.models.maintenance_project import MaintenanceProjectContract
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import (
    maintenance_expense_collection_workbook as ec,
    maintenance_project_identity,
)
from app.services.maintenance_boss_board import _card_contracts
from app.services.maintenance_expense_collection_workbook import WorkbookError


def project_sales_order_nos(db: Session, project_id: str) -> list[str]:
    """项目可用于费用归集的 XSDD：合同台账优先，并兼容已挂靠 WBDD 的销售订单。"""
    values = set(db.scalars(select(MaintenanceProjectContract.contract_no).where(
        MaintenanceProjectContract.project_id == project_id,
    )).all())
    values.update(db.scalars(
        select(FMaintenanceOrder.linked_sales_order_no)
        .join(
            MaintenanceSourceOrderAssignment,
            MaintenanceSourceOrderAssignment.source_order_id
            == FMaintenanceOrder.raw_order_id,
        )
        .where(
            MaintenanceSourceOrderAssignment.project_id == project_id,
            MaintenanceSourceOrderAssignment.is_active.is_(True),
            FMaintenanceOrder.linked_sales_order_no.is_not(None),
        )
    ).all())
    return sorted(value for value in values if value)


def _current_contracts(
    db: Session,
    project_id: str,
    *,
    lock: bool = False,
) -> list[MaintenanceProjectContract]:
    """Only relationships effective at the current business date."""

    today = business_today()
    statement = (
        select(MaintenanceProjectContract)
        .where(
            MaintenanceProjectContract.project_id == project_id,
            MaintenanceProjectContract.effective_from <= today,
            (
                MaintenanceProjectContract.effective_to.is_(None)
                | (MaintenanceProjectContract.effective_to > today)
            ),
        )
        .order_by(
            MaintenanceProjectContract.contract_no,
            MaintenanceProjectContract.project_contract_id,
        )
    )
    if lock:
        statement = statement.with_for_update()
    return list(db.scalars(statement).all())


def _canonical_contract_read_model(db: Session, project_id: str) -> dict:
    """Workbook-safe current contract summary.

    ``_card_contracts`` is the canonical read model shared with the project
    cards.  It deliberately retains a known subtotal alongside
    ``contract_incomplete`` for diagnostic consumers.  A workbook cell labelled
    "contract total", however, must not expose that subtotal as if it were the
    complete project cap.  Mask the amount whenever ownership or completeness
    is unresolved while preserving a real, complete zero.
    """

    card = _card_contracts(db, [project_id]).get(project_id)
    if card is None:
        return {
            "contract_nos": [],
            "amount_inc_tax": None,
            "contract_shared": False,
            "contract_incomplete": True,
        }
    shared = bool(card.get("contract_shared"))
    amount = card.get("amount_inc_tax")
    incomplete = bool(card.get("contract_incomplete")) or amount is None
    return {
        **card,
        "amount_inc_tax": None if shared or incomplete else amount,
        "contract_shared": shared,
        "contract_incomplete": incomplete,
    }


def _current_contract_by_no(
    db: Session,
    project_id: str,
    contract_no: str,
    *,
    lock: bool = False,
) -> MaintenanceProjectContract | None:
    xsdd_norm = maintenance_project_identity.normalize_xsdd(contract_no)
    matches = [
        contract for contract in _current_contracts(db, project_id, lock=lock)
        if (
            maintenance_project_identity.normalize_xsdd(contract.contract_no) == xsdd_norm
            if xsdd_norm else contract.contract_no == contract_no
        )
    ]
    if len(matches) > 1:
        raise WorkbookError(
            "contract_ambiguous",
            f"合同 {contract_no} 当前存在多条生效关系，请先消歧后重新下载",
        )
    return matches[0] if matches else None


def _assigned_xsdd_nos(db: Session, project_id: str) -> set[str]:
    return {
        str(value)
        for value in db.scalars(
            select(FMaintenanceOrder.linked_sales_order_no)
            .join(
                MaintenanceSourceOrderAssignment,
                (MaintenanceSourceOrderAssignment.source_order_id
                 == FMaintenanceOrder.raw_order_id)
                & MaintenanceSourceOrderAssignment.is_active.is_(True),
            )
            .where(
                MaintenanceSourceOrderAssignment.project_id == project_id,
                FMaintenanceOrder.linked_sales_order_no.is_not(None),
                FMaintenanceOrder.linked_sales_order_no != "",
            )
            .group_by(FMaintenanceOrder.linked_sales_order_no)
        ).all()
        if value
    }


def _writable_contract_nos(db: Session, project_id: str) -> set[str]:
    """Current, uniquely owned XSDD identities allowed for expense writes."""

    current = _current_contracts(db, project_id)
    local_counts: dict[str, int] = {}
    for contract in current:
        local_counts[contract.contract_no] = (
            local_counts.get(contract.contract_no, 0) + 1
        )
    candidate_nos = {
        contract_no for contract_no, count in local_counts.items()
        if count == 1
    }
    if not candidate_nos:
        return set()
    today = business_today()
    owner_counts = dict(db.execute(
        select(
            MaintenanceProjectContract.contract_no,
            func.count(func.distinct(MaintenanceProjectContract.project_id)),
        )
        .where(
            MaintenanceProjectContract.contract_no.in_(candidate_nos),
            MaintenanceProjectContract.effective_from <= today,
            (
                MaintenanceProjectContract.effective_to.is_(None)
                | (MaintenanceProjectContract.effective_to > today)
            ),
        )
        .group_by(MaintenanceProjectContract.contract_no)
    ).all())
    return {contract_no for contract_no in candidate_nos
            if int(owner_counts.get(contract_no, 0)) == 1}


def _project_expenses(db: Session, project_id: str) -> list[FProjectExpense]:
    """Editable raw expenses with stable project attribution and current XSDD."""
    return ec.project_expenses(db, project_id)


def _v2_editable_contracts(
    db: Session,
    project_id: str,
    contracts,
) -> list[MaintenanceProjectContract]:
    today = business_today()
    included_current = [
        contract for contract in contracts
        if contract.included_in_total
        and contract.effective_from <= today
        and (contract.effective_to is None or contract.effective_to > today)
    ]
    # 2026-09-02 拍板：合同额对项目负责人/销售与管理员全量放开。
    # 仍要求「当前计入的合同恰好一份」，保证项目总额能一一对应回写到唯一
    # 合同事实；mapped/共享不再硬拒——共享合同可编辑，apply 侧以
    # contract base_version CAS + 审计兜底，共享状态在导出侧提示。
    if len(included_current) != 1:
        return []
    only = included_current[0]
    if only.project_id != project_id:
        return []
    return [only]


def _xsdd_contract_for_project(
    db: Session, project_id: str, row_no: int
) -> tuple[str, MaintenanceProjectContract | None]:
    """合同编号留空 → 按项目唯一挂靠 XSDD 自动回填（多义/缺失整本拒绝）。"""
    xsdd_rows = db.scalars(
        select(FMaintenanceOrder.linked_sales_order_no)
        .join(MaintenanceSourceOrderAssignment,
              (MaintenanceSourceOrderAssignment.source_order_id
               == FMaintenanceOrder.raw_order_id)
              & MaintenanceSourceOrderAssignment.is_active.is_(True))
        .where(
            MaintenanceSourceOrderAssignment.project_id == project_id,
            FMaintenanceOrder.linked_sales_order_no.is_not(None),
        )
        .group_by(FMaintenanceOrder.linked_sales_order_no)
    ).all()
    xsdd_nos = sorted({str(o) for o in xsdd_rows if o})
    if not xsdd_nos:
        raise WorkbookError(
            "contract_not_found",
            f"第 {row_no} 行合同编号留空，但该项目未挂靠任何 XSDD 单据，无法自动回填")
    if len(xsdd_nos) > 1:
        raise WorkbookError(
            "contract_not_found",
            f"第 {row_no} 行合同编号留空，但该项目挂靠多个 XSDD（{'、'.join(xsdd_nos)}），请明确填写")
    contract_no = xsdd_nos[0]
    return contract_no, _current_contract_by_no(db, project_id, contract_no)


def _resolve_plan_contract(db: Session, project_id: str, contract_no: str, row_no: int):
    """Read-only validate: current ledger or deferred current WBDD XSDD."""
    current_contracts = _current_contracts(db, project_id)
    current = _current_contract_by_no(db, project_id, contract_no)
    if current is not None:
        return current
    xsdd = _assigned_xsdd_nos(db, project_id)
    xsdd_norm = maintenance_project_identity.normalize_xsdd(contract_no)
    if any(
        maintenance_project_identity.normalize_xsdd(value) == xsdd_norm
        if xsdd_norm else value == contract_no
        for value in xsdd
    ):
        return None
    available = sorted({contract.contract_no for contract in current_contracts} | xsdd)
    raise WorkbookError(
        "contract_not_found",
        f"第 {row_no} 行合同编号 {contract_no or ''!r} 不属于本项目"
        + (f"（可用：{'、'.join(available[:8])}）" if available else "（本项目还没有合同，请先填挂靠单据上的 XSDD 号）"))
