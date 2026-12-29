"""合同归属复核、缺失合同补建和合同金额应用。"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import config
from app.business_time import business_today
from app.models.maintenance import FProjectExpense
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectContract
from app.models.sales import FSalesOrder
from app.models.system import SysImportBatch
from app.services import (
    maintenance_expense_collection_workbook as ec,
    maintenance_project_identity,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.audit import _write_audit
from app.services.maintenance_master.contracts import (
    _current_contract_by_no,
    _v2_editable_contracts,
)
from app.services.maintenance_master.plans import MasterV2Plan


def _ensure_contract_for_xsdd_apply(
    db: Session,
    *,
    project: MaintenanceProject,
    contract_no: str,
    operated_by: str,
    assigned_xsdd_nos: set[str],
) -> tuple[MaintenanceProjectContract, bool]:
    """Create one current fallback relation inside the locked apply transaction."""

    xsdd_norm = maintenance_project_identity.normalize_xsdd(contract_no)
    same_contract_no = (
        maintenance_project_identity.normalized_xsdd_sql(
            MaintenanceProjectContract.contract_no) == xsdd_norm
        if xsdd_norm else MaintenanceProjectContract.contract_no == contract_no
    )
    contract_id = f"xsdd-{contract_no}"
    try:
        maintenance_project_identity.claim_xsdd_project(
            db,
            value=contract_no,
            project_id=project.project_id,
            source="project_master_workbook",
        )
    except maintenance_project_identity.XsddProjectConflict as exc:
        raise WorkbookError("contract_shared", str(exc)) from exc
    # Serialize this stable identity across projects; project row locks alone do
    # not protect two different projects from concurrently claiming one XSDD.
    db.execute(select(func.pg_advisory_xact_lock(
        func.hashtextextended(f"maintenance-contract:{contract_id}", 0)
    )))
    current = _current_contract_by_no(
        db, project.project_id, contract_no, lock=True)
    today = business_today()
    shared = db.scalar(
        select(MaintenanceProjectContract.project_contract_id)
        .where(
            (
                same_contract_no
                | (
                    MaintenanceProjectContract.contract_id
                    == (current.contract_id if current is not None else contract_id)
                )
            ),
            MaintenanceProjectContract.project_id != project.project_id,
            MaintenanceProjectContract.effective_from <= today,
            (
                MaintenanceProjectContract.effective_to.is_(None)
                | (MaintenanceProjectContract.effective_to > today)
            ),
        )
        .limit(1)
        .with_for_update()
    )
    if shared is not None:
        raise WorkbookError(
            "contract_shared",
            f"合同 {contract_no} 已被其他项目当前使用，请先完成合同归属消歧",
        )
    if current is not None:
        return current, False
    # The caller took order -> active-assignment locks for every referenced
    # XSDD before any detail row or contract lock.  Use that locked snapshot;
    # do not reopen a TOCTOU window with an unlocked ownership query here.
    if not any(
        maintenance_project_identity.normalize_xsdd(value) == xsdd_norm
        if xsdd_norm else value == contract_no
        for value in assigned_xsdd_nos
    ):
        raise WorkbookError(
            "contract_not_found",
            f"合同 {contract_no} 已不再由本项目当前 WBDD 挂靠，请重新下载",
        )
    if project.period_from is None:
        raise WorkbookError(
            "contract_effective_date_missing",
            "项目缺少业务开始日期，无法建立 XSDD 合同关系；请先补齐项目日期",
        )
    effective_from = max(project.period_from, today)
    # A future relation also overlaps the open-ended fallback window.
    overlapping = db.scalar(
        select(MaintenanceProjectContract.project_contract_id)
        .where(
            same_contract_no,
            MaintenanceProjectContract.effective_to.is_(None)
            | (MaintenanceProjectContract.effective_to > effective_from),
        )
        .order_by(MaintenanceProjectContract.project_contract_id)
        .limit(1)
        .with_for_update()
    )
    if overlapping is not None:
        raise WorkbookError(
            "contract_interval_overlap",
            f"合同 {contract_no} 已有关系与拟建生效区间重叠，请先核对合同期间",
        )
    sales_candidates = list(db.execute(
        select(
            FSalesOrder.id,
            FSalesOrder.amount_ex_tax,
            FSalesOrder.tax_rate,
        )
        .join(SysImportBatch, SysImportBatch.id == FSalesOrder.import_batch_id)
        .where(
            (
                maintenance_project_identity.normalized_xsdd_sql(
                    FSalesOrder.order_no) == xsdd_norm
                if xsdd_norm else FSalesOrder.order_no == contract_no
            ),
            FSalesOrder.data_status == config.ACTIVE_STATUS,
            FSalesOrder.amount_ex_tax.is_not(None),
            SysImportBatch.file_type == "sales",
            SysImportBatch.status == "success",
        )
        .order_by(
            SysImportBatch.uploaded_at.desc().nullslast(),
            FSalesOrder.created_at.desc().nullslast(),
            FSalesOrder.import_batch_id.desc(),
            FSalesOrder.id.desc(),
        )
        .with_for_update(of=FSalesOrder)
    ).all())
    economic_candidates = {
        (
            Decimal(str(row.amount_ex_tax)),
            Decimal(str(row.tax_rate)) if row.tax_rate is not None else None,
        )
        for row in sales_candidates
    }
    if len(economic_candidates) > 1:
        raise WorkbookError(
            "sales_order_ambiguous",
            f"销售订单 {contract_no} 存在多条有效且金额/税率冲突的成功导入记录，"
            "无法自动建立合同关系，请先完成销售订单消歧。",
        )
    sale = sales_candidates[0] if sales_candidates else None
    amount_ex_tax = (
        Decimal(str(sale.amount_ex_tax)) if sale is not None else None
    )
    tax_rate = (
        Decimal(str(sale.tax_rate))
        if sale is not None and sale.tax_rate is not None else None
    )
    inc_tax = (
        amount_ex_tax * (Decimal("1") + tax_rate)
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) \
        if amount_ex_tax is not None and tax_rate is not None else None
    contract = MaintenanceProjectContract(
        project_contract_id=str(uuid4()),
        project_id=project.project_id,
        contract_id=contract_id,
        contract_no=contract_no,
        contract_amount=amount_ex_tax,
        amount_inc_tax=inc_tax,
        contract_status="正常",
        status_mapping_state="mapped",
        status_mapping_version="workbook-v2-xsdd",
        included_in_total=True,
        effective_from=effective_from,
        source="sales_fallback",
        version=1,
    )
    db.add(contract)
    db.flush()
    _write_audit(
        db,
        project_id=project.project_id,
        entity_type="project_contract",
        entity_id=contract.project_contract_id,
        action="CREATE",
        operated_by=operated_by,
        reason="项目总表应用时按当前 XSDD 建立合同关系",
        after={"contract_no": contract_no, "source": "sales_fallback"},
    )
    return contract, True


def apply_contracts(
    db: Session,
    plan: MasterV2Plan,
    *,
    ensure_contract: Callable[..., tuple[MaintenanceProjectContract, bool]],
    project: MaintenanceProject,
    plan_contract_nos: set[str],
    prelock_void_contract_nos: set[str],
    assigned_xsdd_nos: set[str],
    operated_by: str,
    audit_reason: str,
) -> tuple[dict[str, MaintenanceProjectContract], tuple[ec.CollectionOp, ...], bool]:
    """锁内复核合同归属，供 05 回款和 02 计划共用同一批合同。"""
    from app.services import maintenance_project_operations as operations

    operating_fact_changed = False
    locked_void_contract_nos = {
        str(value)
        for value in db.scalars(
            select(FProjectExpense.linked_sales_order_no).where(
                FProjectExpense.raw_line_id.in_(plan.expense_voids),
                FProjectExpense.linked_sales_order_no.is_not(None),
            )
        ).all()
        if value
    } if plan.expense_voids else set()
    if not locked_void_contract_nos.issubset(prelock_void_contract_nos):
        raise WorkbookError(
            "expense_not_in_project",
            "报销归集合同在应用前已变化，请重新下载",
        )
    needed_contract_nos = sorted(plan_contract_nos | locked_void_contract_nos)
    current_contract_by_no: dict[str, MaintenanceProjectContract] = {}
    contracts_by_identity: dict[str, MaintenanceProjectContract] = {}
    for contract_no in needed_contract_nos:
        identity = maintenance_project_identity.normalize_xsdd(contract_no) or contract_no
        if identity in contracts_by_identity:
            current_contract_by_no[contract_no] = contracts_by_identity[identity]
            continue
        contract, contract_created = ensure_contract(
            db,
            project=project,
            contract_no=contract_no,
            operated_by=operated_by,
            assigned_xsdd_nos=assigned_xsdd_nos,
        )
        current_contract_by_no[contract_no] = contract
        contracts_by_identity[identity] = contract
        operating_fact_changed = contract_created or operating_fact_changed
    receipt_ops = tuple(
        ec.CollectionOp(
            operation=operation.operation,
            project_contract_id=current_contract_by_no[
                operation.contract_no
            ].project_contract_id,
            contract_no=operation.contract_no,
            report_month=operation.report_month,
            cumulative_amount=operation.cumulative_amount,
            receipt_reference=operation.receipt_reference,
            remark=operation.remark,
            collection_status=operation.collection_status,
        )
        for operation in plan.receipt_ops
    )
    if plan.contract_amount_change is not None:
        change = plan.contract_amount_change
        # Direct contract create/update also takes the state and project locks.
        # Therefore no second current contract can appear after this recheck.
        contracts = list(db.scalars(
            select(MaintenanceProjectContract)
            .where(MaintenanceProjectContract.project_id == plan.project_id)
            .order_by(MaintenanceProjectContract.project_contract_id)
            .with_for_update()
        ))
        editable_contracts = _v2_editable_contracts(db, plan.project_id, contracts)
        if (len(editable_contracts) != 1
                or editable_contracts[0].project_contract_id
                != change.project_contract_id):
            raise WorkbookError(
                "contract_total_ambiguous",
                "合同关系已变化，当前项目不再只有一条生效计入合同，请重新下载",
            )
        contract = editable_contracts[0]
        if contract.version != change.base_version:
            raise WorkbookError(
                "stale_contract",
                f"合同金额已被他人更新（当前版本 {contract.version}），请重新下载后再改",
            )
        before_amount = contract.amount_inc_tax
        if before_amount != change.amount_inc_tax:
            before = operations.contract_dict(contract)
            contract.amount_inc_tax = change.amount_inc_tax
            contract.source = "project_master_workbook"
            contract.version += 1
            operations._audit_contract(
                db,
                contract,
                action="workbook_update_amount",
                operated_by=operated_by,
                reason=audit_reason,
                before=before,
                after=operations.contract_dict(contract),
            )
            operating_fact_changed = True
    return current_contract_by_no, receipt_ops, operating_fact_changed
