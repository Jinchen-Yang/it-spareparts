"""V2 项目概览和回款计划。"""

from __future__ import annotations

from decimal import Decimal

from openpyxl.styles import Alignment, Font
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import FMaintenanceOrder, MaintenanceManualCostOverride
from app.models.maintenance_manager import MaintenanceCollectionMilestone
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_periods
from app.services.maintenance_master.contracts import (
    _canonical_contract_read_model,
    _v2_editable_contracts,
    project_sales_order_nos,
)
from app.services.maintenance_master.formatting import (
    _v2_append_example_row,
    _v2_finalize,
    _v2_header,
)
from app.services.maintenance_master.layout import (
    V2_EDITABLE,
    V2_PLAN_HEADERS,
    V2_READONLY,
    V2_SHEET_OVERVIEW,
    V2_SHEET_PLAN,
    V2_TITLE,
)
from app.services.maintenance_master.values import _line_cost_evidence


def _project_order_salesperson(db: Session, project_id: str) -> str | None:
    """项目销售人员（2026-08-20 用户口径）：本项目挂靠需求单上的销售众数。

    调用方仅可在 canonical salesperson 未人工覆盖时使用这个遗留兜底值。
    """
    from app.services import maintenance_demands
    from app.services.query_filters import active_orders

    rows = db.execute(active_orders(
        select(FMaintenanceOrder.salesperson, func.count())
        .join(MaintenanceSourceOrderAssignment,
              (MaintenanceSourceOrderAssignment.source_order_id
               == FMaintenanceOrder.raw_order_id)
              & MaintenanceSourceOrderAssignment.is_active.is_(True))
        .where(
            MaintenanceSourceOrderAssignment.project_id == project_id,
            FMaintenanceOrder.salesperson.is_not(None),
            FMaintenanceOrder.salesperson != "",
            maintenance_demands.active_demand_condition(),
        )
        .group_by(FMaintenanceOrder.salesperson)
        .order_by(func.count().desc())
        .limit(1),
        FMaintenanceOrder,
    )).all()
    return rows[0][0] if rows else None


def _account_display_name(db: Session, username: str | None) -> str | None:
    """账号 → 显示人名（找不到回退账号本身）。"""
    if not username:
        return None
    from app.models.system import SysUser

    row = db.execute(
        select(SysUser.display_name).where(SysUser.username == username)
    ).scalar_one_or_none()
    return row or username


def _account_display_names(db: Session, usernames: set[str | None]) -> dict[str, str]:
    """批量：账号 → 显示人名（停用账号照常解析；无显示名不臆造，不入结果）。"""
    valid = {u for u in usernames if u}
    if not valid:
        return {}
    from app.models.system import SysUser

    rows = db.execute(
        select(SysUser.username, SysUser.display_name).where(SysUser.username.in_(valid))
    ).all()
    return {u: name.strip() for u, name in rows if name and name.strip()}


def _account_with_name(account: str | None, name: str | None) -> str | None:
    """导出统一口径：账号后附显示人名「账号（姓名）」（D-0062）；无显示名原样返回账号。"""
    if not account:
        return None
    return f"{account}（{name}）" if name else account


def _v2_build_overview(wb, project, contracts, db, lines) -> None:
    ws = wb.create_sheet(V2_SHEET_OVERVIEW)
    ws.append(["项目总览", None])
    ws.merge_cells("A1:B1")
    ws["A1"].fill = V2_TITLE
    ws["A1"].font = Font(bold=True, color="FFFFFF", size=14)
    card = _canonical_contract_read_model(db, project.project_id)
    # 展示与卡片共用同一总额函数；不在工作簿里再发明第三套税口径。
    # canonical read model 可能携带诊断用的已知小计；总表必须在不完整/共享时
    # fail closed，不能把小计标成“合同总额”或据此计算成本率。
    total_contract = card["amount_inc_tax"]
    contract_shared = card["contract_shared"]
    contract_incomplete = card["contract_incomplete"]
    editable_contracts = _v2_editable_contracts(db, project.project_id, contracts)
    today = business_today()
    current_included = [
        contract for contract in contracts
        if contract.included_in_total
        and contract.effective_from <= today
        and (contract.effective_to is None or contract.effective_to > today)
    ]
    if len(editable_contracts) == 1:
        contract_edit_state = (
            "可编辑：写回唯一当前含税合同事实"
            + ("（注意：该合同跨项目共享，修改将影响所有计入项目）"
               if contract_shared else "")
        )
    elif contract_shared:
        contract_edit_state = "只读：多份当前计入合同且存在共享，须先收敛合同关系"
    elif len(current_included) > 1:
        contract_edit_state = "只读：当前有多份合同，须逐合同维护，不能把项目总额写入其中一份"
    elif not current_included:
        contract_edit_state = "只读：仅有 XSDD 参考或尚无合同台账，请先建立唯一合同关系"
    else:
        contract_edit_state = "只读：当前合同事实不完整，请先完成合同治理"
    # 2026-08-19：备件成本合并人工覆盖——主表无成本但有 override 的行按
    # override 含税金额×数量计入（与看板/面板口径一致）
    line_ids = [line.id for line, _order, _pid in lines]
    override_map = {
        item.line_id: item for item in db.scalars(
            select(MaintenanceManualCostOverride).where(
                MaintenanceManualCostOverride.line_id.in_(line_ids),
                MaintenanceManualCostOverride.active.is_(True),
            )
        )
    } if line_ids else {}

    cost_facts = [
        _line_cost_evidence(line, override_map.get(line.id), basis="inc")
        for line, _order, _pid in lines
    ]
    missing_cost_lines = sum(
        fact["tier"] == "missing" for fact in cost_facts
    )
    cost = sum(
        (fact["amount"] for fact in cost_facts if fact["amount"] is not None),
        Decimal("0"),
    )
    cost_complete = bool(cost_facts) and missing_cost_lines == 0
    values = [
        ("项目编号", project.project_code), ("项目名称", project.display_name),
        # 生命周期与服务期必须同源，否则同一行自相矛盾（见上）。
        ("生命周期", maintenance_periods.lifecycle_status(
            project.period_from, project.period_to, business_today())),
        ("服务期", f"{project.period_from or '—'} ~ {project.period_to or '—'}"),
        # 负责人＝项目经理（显示人名）；销售人员＝canonical 优先，未人工覆盖的
        # 遗留空值才回落到挂靠需求单众数；CMO＝台账来源（无台账则缺）。
        ("项目经理（负责人）",
         _account_display_name(db, project.project_manager_id) or "未关联账号"),
        (
            "销售人员",
            (
                project.salesperson
                if project.salesperson_override_active
                else (
                    project.salesperson
                    or _project_order_salesperson(db, project.project_id)
                )
            )
            or "—",
        ),
        ("CMO", project.cmo_name or "—"),
        ("合同编号", "、".join(c.contract_no for c in contracts) or "—"),
        ("合同总额（含税）", str(total_contract) if total_contract is not None else "—"),
        ("合同总额编辑状态", contract_edit_state),
        ("合同额口径", (
            "合同事实不完整/存在共享冲突"
            if contract_shared or contract_incomplete
            else "含税合同事实"
        )),
        # 完整且为 0 是真实零；有任一缺口时已知小计不是完整项目成本，不能冒充。
        ("备件成本（含税）", str(cost) if cost_complete else "—"),
        ("成本率", (
            f"{(cost / total_contract * 100).quantize(Decimal('0.1'))}%"
            if cost_complete and total_contract and total_contract > 0 else "—"
        )),
        ("缺成本行数", missing_cost_lines),
        ("项目备注", project.project_note),
    ]
    for item in values:
        ws.append(list(item))
        if item[0] == "项目备注":
            cell = ws.cell(ws.max_row, 2)
            # A note beginning with '=' is still text, never an Excel formula.
            cell.data_type = "s"
            cell.fill = V2_EDITABLE
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if item[0] == "合同总额（含税）":
            # 只有“唯一生效且计入总额”的合同，项目总额才能无歧义地回写到一条
            # 合同事实。多合同不自动分摊；无合同不凭空创建身份。
            if len(editable_contracts) == 1:
                ws.cell(ws.max_row, 2).fill = V2_EDITABLE
            else:
                ws.cell(ws.max_row, 2).fill = V2_READONLY
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 54
    ws.freeze_panes = "A2"


def _v2_build_plan(wb, db, project_id: str, contracts) -> None:
    ws = wb.create_sheet(V2_SHEET_PLAN)
    _v2_header(ws, V2_PLAN_HEADERS, editable={1, 2, 3, 4, 5, 6, 12})
    contract_by_id = {c.project_contract_id: c.contract_no for c in contracts}
    milestones = list(db.scalars(select(MaintenanceCollectionMilestone).where(
        MaintenanceCollectionMilestone.project_id == project_id,
        MaintenanceCollectionMilestone.is_active.is_(True),
        MaintenanceCollectionMilestone.project_contract_id.in_(contract_by_id),
    ).order_by(MaintenanceCollectionMilestone.project_contract_id, MaintenanceCollectionMilestone.sequence)))
    cumulative: dict[str, Decimal] = {}
    for milestone in milestones:
        contract_no = contract_by_id.get(milestone.project_contract_id, "")
        cumulative[contract_no] = cumulative.get(contract_no, Decimal(0)) + (milestone.planned_amount or Decimal(0))
        ws.append([
            "", contract_no, milestone.sequence, milestone.planned_date,
            milestone.date_precision, milestone.planned_amount,
            cumulative[contract_no], "—", "未上报", milestone.follow_up_status,
            project_id, milestone.follow_up_note or "", milestone.milestone_id, milestone.version,
        ])
    for _ in range(4):
        ws.append([""] * len(V2_PLAN_HEADERS))
    sample_contract = ((contracts[0].contract_no if contracts else None)
                       or next(iter(project_sales_order_nos(db, project_id)), ""))
    _v2_append_example_row(ws, V2_PLAN_HEADERS, {
        "操作": "示例",
        "合同编号": sample_contract or "（先在需求单挂靠后自动获得 XSDD）",
        "期次": 1,
        "计划回款日期": "2026-09-30",
        "日期精度": "day",
        "计划回款金额（含税）": 50000,
        "备注": "新增一条计划：操作选 CREATE，按合同节点填期次/日期/金额",
    })
    _v2_finalize(ws, V2_PLAN_HEADERS, hidden_from=13,
                 editable={1, 2, 3, 4, 5, 6, 12}, operation_col=1)
