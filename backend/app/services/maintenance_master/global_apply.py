"""全项目行级补价应用和重放。"""

from __future__ import annotations

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app import config
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import GLOBAL_SHEET
from app.services.maintenance_master.legacy_apply import apply
from app.services.maintenance_master.legacy_locks import (
    _global_refill_matches_override,
    _lock_global_refill_rows,
)
from app.services.maintenance_master.plans import CostRefill, MasterPlan
from app.services.maintenance_master.values import _line_cost_evidence


def apply_global_lines(
    db: Session,
    plan: MasterPlan,
    *,
    operated_by: str,
    import_batch_id: str,
    allowed_project_ids: set[str] | None = None,
) -> dict:
    """Recheck global-workbook row scope immediately before any write."""
    if (
        plan.project_id is not None
        or plan.site_flags
        or plan.inner is not None
        or plan.sheets != (GLOBAL_SHEET,)
    ):
        raise WorkbookError("invalid_plan", "全局备件工作簿计划无效，请重新上传")
    line_ids = [
        int(refill.line_id)
        for refill in plan.cost_refills
        if refill.line_id is not None
    ]
    if len(line_ids) != len(plan.cost_refills):
        raise WorkbookError("invalid_plan", "全局备件工作簿包含无效行，请重新上传")

    # The global sheet can touch several projects in one upload.  Freeze the
    # complete project set before taking any order/assignment/detail lock so a
    # concurrent reassignment cannot create state -> fact / fact -> state
    # inversion or leave one affected workbook token unchanged.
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
    probed_rows = list(db.execute(
        select(
            FMaintenanceLine.id,
            MaintenanceSourceOrderAssignment.project_id,
        )
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(
            MaintenanceSourceOrderAssignment,
            and_(
                MaintenanceSourceOrderAssignment.source_order_id
                == FMaintenanceOrder.raw_order_id,
                MaintenanceSourceOrderAssignment.is_active.is_(True),
            ),
        )
        .where(FMaintenanceLine.id.in_(sorted(set(line_ids))))
        .order_by(FMaintenanceLine.id)
    ).all())
    probed_project_ids = {project_id for _line_id, project_id in probed_rows}
    if (
        {line_id for line_id, _project_id in probed_rows} != set(line_ids)
        or (
            allowed_project_ids is not None
            and not probed_project_ids.issubset(allowed_project_ids)
        )
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已改派或不在当前可见项目范围的备件行，请重新下载",
        )
    from app.services import maintenance_project_operations as operations

    workbook_states = operations.lock_workbook_states(
        db,
        project_ids=probed_project_ids,
    )
    if probed_project_ids:
        locked_projects = set(db.scalars(
            select(MaintenanceProject.project_id)
            .where(
                MaintenanceProject.project_id.in_(sorted(probed_project_ids)),
                MaintenanceProject.is_active.is_(True),
            )
            .order_by(MaintenanceProject.project_id)
            .with_for_update()
        ).all())
        if locked_projects != probed_project_ids:
            raise WorkbookError(
                "project_scope_denied",
                "工作簿包含已归档或已不存在的项目，请重新下载",
            )

    lines_by_id, overrides_by_line, line_project_ids = _lock_global_refill_rows(
        db,
        line_ids=line_ids,
        allowed_project_ids=allowed_project_ids,
        prelocked_project_ids=set(workbook_states),
    )
    effective_refills: list[CostRefill] = []
    replayed_line_ids: list[int] = []
    for refill in sorted(plan.cost_refills, key=lambda item: item.line_id or -1):
        line = lines_by_id.get(int(refill.line_id))
        if line is None:
            raise WorkbookError(
                "project_scope_denied",
                "工作簿包含已不存在或不在当前可见项目范围的备件行，请重新下载",
            )
        override = overrides_by_line.get(int(refill.line_id))
        if _global_refill_matches_override(refill, override):
            replayed_line_ids.append(int(refill.line_id))
            continue
        expected_version = refill.base_override_version
        current_version = override.version if override is not None else None
        if current_version != expected_version:
            raise WorkbookError(
                "stale_cost_override",
                f"备件行 {refill.line_id} 的人工成本已被他人更新，请重新下载后再改",
            )
        if (
            override is not None
            and override.active != refill.base_override_active
        ):
            raise WorkbookError(
                "stale_cost_override",
                f"备件行 {refill.line_id} 的人工成本状态已变化，请重新下载后再改",
            )
        current_ex = _line_cost_evidence(line, override, basis="ex")["unit_cost"]
        current_inc = _line_cost_evidence(line, override, basis="inc")["unit_cost"]
        if (
            current_ex != refill.base_unit_cost_ex_tax
            or current_inc != refill.base_unit_cost_inc_tax
        ):
            raise WorkbookError(
                "stale_cost_fact",
                f"备件行 {refill.line_id} 的系统成本已变化，请重新下载后再改",
            )
        effective_refills.append(refill)

    effective_plan = MasterPlan(
        project_id=None,
        cost_refills=tuple(effective_refills),
        sheets=plan.sheets,
    )
    result = apply(
        db,
        effective_plan,
        operated_by=operated_by,
        import_batch_id=import_batch_id,
        _prelocked_workbook_states=workbook_states,
        _line_project_ids=line_project_ids,
    )
    # An ACK-loss replay reports the original requested count while making no
    # second mutation/version bump.
    result["cost_refills"] = len(plan.cost_refills)
    result["replayed_line_ids"] = replayed_line_ids
    return result
