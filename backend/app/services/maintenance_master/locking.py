"""总表写入按统一顺序获取项目、归属和业务事实锁。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import config
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder, FProjectExpense
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import MaintenanceProjectWorkbookState
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_project_identity, maintenance_site_issue_merge as site_merges
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.plans import MasterV2Plan
from app.services.maintenance_master.row_guards import _v2_recheck_row_guards
from app.services.maintenance_master.scope import _v2_assert_entity_scope
from app.services.maintenance_master.site_numbers import _v2_check_site_issue_numbers


@dataclass(frozen=True)
class LockedProject:
    project: MaintenanceProject
    states: dict[str, MaintenanceProjectWorkbookState]
    contract_nos: set[str]
    void_contract_nos: set[str]


def lock_project(db: Session, plan: MasterV2Plan) -> LockedProject:
    from app.services import maintenance_project_operations as operations

    # Global write lock order for the complete workbook transaction:
    # data-change advisory -> workbook states(sorted) -> project -> source
    # order -> assignment -> detail facts.  Import/recompute already take the
    # advisory first; doing the same here prevents state->global inversion when
    # this apply later cascades a demand tombstone or recomputes line costs.
    db.execute(
        select(func.pg_advisory_xact_lock(config.DATA_CHANGE_ADVISORY_LOCK_KEY))
    )
    # 取锁之后必须清掉 identity map：validate_* 全程在这把锁之外读服务端值，
    # 并把读到的每一行留在了本 Session 里。不 expire，apply 侧的 db.get() 会
    # 命中旧对象一条 SQL 都不发，SELECT ... FOR UPDATE 也不会覆盖已加载属性
    # ——于是「加锁后复检版本号」变成拿陈旧值跟陈旧值比，永远判「没变」。
    # 实测：同一事务里原生 SQL FOR UPDATE 读到 (version=2, amount=99999)，
    # ORM 读到 (1, 10000)，且返回的就是 validate 期那个对象。
    # 安全前提：validate_* 只读（无 db.add/flush/commit/属性赋值），
    # SessionLocal 是 autoflush=False（app/db.py），此处无待写改动可丢。
    #
    # 有了这一句，锁内**第一次**读到的就是真实行，因此除「取锁阶段」的加锁
    # 读之外，一律不要再加 populate_existing：autoflush=False 下，写阶段的
    # 重读若 repopulate，会把尚未 flush 的改动直接冲掉（同一行既改数量又填
    # 人工成本时，数量会被静默丢弃而成本照常提交 —— Codex P1，2026-09-04，
    # 已有回归用例守着）。持锁之后没人能在我们脚下改数据，一次新鲜读就够。
    db.expire_all()
    project_exists = db.scalar(
        select(MaintenanceProject.project_id).where(
            MaintenanceProject.project_id == plan.project_id)
    )
    if project_exists is None:
        raise WorkbookError("project_not_editable", "项目已不存在，请重新下载")
    state_project_ids = {plan.project_id}
    assignment_source_ids = {
        change.source_order_id for change in plan.assignment_changes
    }
    prestate_contract_nos = {
        change.contract_no for change in plan.milestone_changes
    } | {
        operation.contract_no for operation in plan.receipt_ops
    } | {
        update.contract_no for update in plan.expense_updates
        if update.contract_no
    }
    prestate_assignment_xsdds = list(db.scalars(
        select(FMaintenanceOrder.linked_sales_order_no).where(
            FMaintenanceOrder.raw_order_id.in_(assignment_source_ids or {""}),
            FMaintenanceOrder.linked_sales_order_no.is_not(None),
        )
    ))
    # VOID is identity-bound, so its contract comes from the raw fact, never
    # from an editable workbook cell.  This unlocked pre-read only defines the
    # advisory-lock envelope; the value is re-read after the expense row lock.
    prelock_void_contract_nos = {
        str(value)
        for value in db.scalars(
            select(FProjectExpense.linked_sales_order_no).where(
                FProjectExpense.raw_line_id.in_(plan.expense_voids),
                FProjectExpense.linked_sales_order_no.is_not(None),
            )
        ).all()
        if value
    } if plan.expense_voids else set()
    # XSDD advisory identities are absent-row locks and therefore precede every
    # workbook/project row lock.  Later contract/assignment triggers reacquire
    # the same transaction locks without creating a state -> identity inversion.
    maintenance_project_identity.lock_xsdd_identities(
        db,
        prestate_contract_nos
        | set(prestate_assignment_xsdds)
        | prelock_void_contract_nos,
    )
    if assignment_source_ids:
        state_project_ids.update(
            value
            for value in db.scalars(
                select(MaintenanceSourceOrderAssignment.project_id).where(
                    MaintenanceSourceOrderAssignment.source_order_id.in_(
                        assignment_source_ids
                    ),
                    MaintenanceSourceOrderAssignment.is_active.is_(True),
                )
            ).all()
            if value
        )
    void_line_ids = {
        int(refill.line_id)
        for refill in plan.cost_refills
        if (
            refill.operation == "VOID"
            and refill.line_id is not None
            and not refill.is_create
        )
    }
    if void_line_ids:
        # A line-level VOID may cascade into an order tombstone and deactivate
        # its active assignment.  Include every current owner in the same
        # initial sorted state-lock pass; the cascade service only reuses this
        # map and fails closed if ownership changes afterwards.
        state_project_ids.update(
            value
            for value in db.scalars(
                select(MaintenanceSourceOrderAssignment.project_id)
                .join(
                    FMaintenanceOrder,
                    FMaintenanceOrder.raw_order_id
                    == MaintenanceSourceOrderAssignment.source_order_id,
                )
                .join(
                    FMaintenanceLine,
                    FMaintenanceLine.order_id == FMaintenanceOrder.id,
                )
                .where(
                    FMaintenanceLine.id.in_(sorted(void_line_ids)),
                    MaintenanceSourceOrderAssignment.is_active.is_(True),
                )
            ).all()
            if value
        )
    workbook_states = operations.lock_workbook_states(
        db,
        project_ids=state_project_ids,
    )
    project = db.scalar(
        select(MaintenanceProject)
        .where(MaintenanceProject.project_id == plan.project_id)
        .with_for_update()
    )
    if project is None or not project.is_active:
        raise WorkbookError("project_not_editable", "项目已不存在或归档，请重新下载")
    return LockedProject(project, workbook_states, prestate_contract_nos, prelock_void_contract_nos)


def lock_targets(
    db: Session, plan: MasterV2Plan, locked: LockedProject,
) -> tuple[bool, set[str], dict[str, tuple[str, date]]]:
    workbook_state = locked.states[plan.project_id]
    carries_export_identity = bool(plan.export_id or plan.file_sha256)
    if carries_export_identity and (
        plan.expected_workbook_revision is None
        or not plan.expected_workbook_data_version
    ):
        raise WorkbookError(
            "invalid_concurrency_token",
            "工作簿缺少项目并发版本，请重新下载当前项目总表。",
        )
    # 2.7.0：整本 revision 不再硬拒（行级基线三路合并已区分用户改动与
    # 导出旧值）；漂移仅记录，供回执与审计观测。
    revision_drift = bool(
        plan.expected_workbook_revision is not None
        and (
            workbook_state.revision != plan.expected_workbook_revision
            or workbook_state.data_version != plan.expected_workbook_data_version
        )
    )
    if plan.conflicts and not plan.force_takeover:
        raise WorkbookError(
            "row_conflicts",
            "部分行已被他人更新，本次上传未写入任何数据；请处理后重试或选择强制接管。",
            issues=[dict(item) for item in plan.conflicts],
        )
    prelock_contract_nos = locked.contract_nos | locked.void_contract_nos
    # The plan may have been validated minutes earlier.  Rebuild all live
    # ownership sets and lock the target facts before *any* contract, demand,
    # site, or expense write, so a stale/crafted plan fails as one zero-write
    # transaction.
    assigned_xsdd_nos = _v2_assert_entity_scope(
        db,
        project_id=plan.project_id,
        part_ids={
            int(refill.line_id)
            for refill in plan.cost_refills
            if not refill.is_create and refill.line_id is not None
        },
        site_ids={
            flag.issue_line_id for flag in plan.site_flags if not flag.is_create
        },
        expense_ids=(
            {
                update.raw_line_id
                for update in plan.expense_updates
                if not getattr(update, "is_create", False)
            }
            | set(plan.expense_voids)
        ),
        linked_sales_order_nos=prelock_contract_nos,
        lock_rows=True,
        lock_site_merge_scope=bool(plan.site_flags or plan.site_issue_merges),
    )
    # 行锁已在手且读的是新鲜值：此刻复核 validate 时刻的行指纹。必须在任何写
    # 之前 —— 冲突时整本零写入，由调用方 rollback。
    _v2_recheck_row_guards(db, plan)
    requested_headers = _v2_check_site_issue_numbers(db, plan.project_id, plan.site_flags)
    participant_ids = {source["issue_id"] for item in plan.site_issue_merges for source in item["sources"]}
    site_merges.references.snapshot_references(db, participant_ids, lock=True)
    current_merges = site_merges.plan_merges(db, plan.project_id, requested_headers, plan.site_flags,
        intents=plan.site_header_intents, issue_rows=plan.site_issue_rows)
    if current_merges != plan.site_issue_merges:
        raise WorkbookError("stale_site_issue_merge",
            "领用单合并对象、明细或单头已变化，本次未写入；请重新校验并核对合并计划后再应用")
    return revision_drift, assigned_xsdd_nos, requested_headers
