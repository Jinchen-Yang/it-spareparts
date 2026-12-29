"""V2 使用说明、字段词典和只读返还收货台账。"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from openpyxl.styles import Font
from sqlalchemy import select

from app.services.maintenance_master.export_overview import (
    _account_display_names,
    _account_with_name,
)
from app.services.maintenance_master.formatting import _v2_finalize, _v2_header, wrap_cell
from app.services.maintenance_master.layout import (
    V2_SHEET_DICTIONARY,
    V2_SHEET_RETURN_LEDGER,
    V2_SHEET_USAGE,
    V2_TITLE,
)
from app.services.maintenance_workbook_v2_values import _v2_hash_value


def _v2_build_usage(wb) -> None:
    """00_使用说明：怎么改、怎么删、哪些能改（黄底）、防呆规则。"""
    ws = wb.create_sheet(V2_SHEET_USAGE)
    rows = [
        ("如何使用本项目总表", ""),
        ("", ""),
        ("【总原则】", "黄底单元格 = 可以修改；其他颜色/无底色 = 系统只读，改了会被拒绝并要求重新下载。"),
        ("", "每个数据行的第 1 列是「操作」下拉框：留空=更新该行 / UPDATE=更新 / VOID=作废该行 / CREATE=新增行（只用于表尾空白行）。"),
        ("", ""),
        ("【03 备件明细】", ""),
        ("领用数量、退回数量", "下载时自动回填，只读。同一需求单同一 PN 的合计只在第一行显示。0 表示暂无已关联的有效记录。"),
        ("退回数量", "包含已返旧件、未使用退回和未分类实收。需核对的记录请查看项目中的领用退回表。"),
        ("改需求数量/退货数量", "直接改黄底单元格，回传后系统按（需求数量－退货数量）× 单价重算成本。"),
        ("改 PN", "填新的标准 PN（必须能匹配备件主数据），回传后行会整体换绑新备件。"),
        ("新增一行", "在表尾空白行：操作列选 CREATE，填 维保单号（必须是本项目已有需求单）+ PN + 数量。"),
        ("删除一行", "两种等价方式：① 操作列选 VOID；② 直接把该行整行删掉。回传后该行作废，不再进入任何统计与导出。"),
        ("整单删除", "把该单的所有行都删掉/标 VOID，回传后整张需求单自动作废（可由管理员在系统内恢复）。"),
        ("【04 费用报销】", ""),
        ("删除一行", "直接删行或操作列选 VOID。作废的行从此不再导出、不计金额。"),
        ("新增一行", "表尾填 费用单号+明细序号+报销日期+金额+归集键（XSDD），操作列留空或 CREATE。"),
        ("【02 回款计划】", "计划=打算什么时候收多少钱：一行一个合同期次。操作选 CREATE 新增，填合同号、期次（第几期）、计划回款日期、金额；改已有行选 UPDATE（带基础版本防冲突）；作废选 VOID。"),
        ("【05 实收回款】", "实收=每月实际收到的累计数：同一合同同一月份只保留一行，报告月份填 YYYY-MM，金额填「截至该月累计实收」（不是当月增量）。同月重复上传=覆盖更新，凭证号选填。"),
        ("【06 领用返还】", "新增领用填完整日期 YYYY-MM-DD、PN、正数量，实体ID留空；领用单号选填，留空时自动编号。WBDD 填在单号列时保留为关联需求单号，并另生成领用编号。"),
        ("已有领用与真正的新领用", "若相同 WBDD+PN+SN 已存在，请保留实体ID在原行修改，切勿追加实体ID为空的副本；真正的新领用请将领用单号留空自动编号（或使用尚未占用的单号）。"),
        ("自动编号与重传", "同一本文件原样重传或排序不会重复新增；相同内容的多行仍分别保留。首次导入后请重新下载，后续修改保留实体ID；不要把已导入记录再次作为新行粘贴。关联需求单号只读。"),
        ("领用地址", "实际领用地址，同单只需改一行。缺列或留空保留已有地址；清空请在地址操作填‘清空’。同单填写不同新地址时保留原址并提示，其他合法内容继续处理。"),
        ("删除领用行", "2026-08-23 起：直接把该行整行删掉再上传 = 该领用行作废（退出成本与返还计算）；一张单的行全删 = 整单作废。"),
        ("【灰色示例行】", "每个数据页最后一行灰色斜体是填写示例，系统上传时自动忽略，不会入库——照着它的格式填，填完可保留或删除该行。"),
        ("", ""),
        ("【安全规则】", ""),
        ("行数防呆", "上传的数据行少于导出时的一半 → 整本拒绝（防止筛选后误传删掉大片数据）。"),
        ("缺行判定", "「删行=作废」只对下载时存在的行生效；下载之后系统里新导入的行不受影响。"),
        ("原样回传", "基于「本次下载」的文件什么都不改直接传回去 = 零变更（幂等）。注意：已经应用过一次的旧文件再传，其中已作废的行会被拒绝（提示重新下载），这是正常的保护。"),
        ("改错了怎么办", "行级作废需管理员在系统内恢复；整单作废同。恢复入口：维保需求单页面 → 搜索（勾选「含已作废」）→ 恢复。"),
    ]
    for k, v in rows:
        ws.append([k, v])
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 100
    ws["A1"].fill = V2_TITLE
    ws["A1"].font = Font(bold=True, color="FFFFFF", size=14)
    ws.merge_cells("A1:B1")
    for r in range(1, ws.max_row + 1):
        a = ws.cell(r, 1)
        if a.value and str(a.value).startswith("【"):
            a.font = Font(bold=True)
        wrap_cell(ws.cell(r, 2))


def _v2_build_dictionary(wb) -> None:
    ws = wb.create_sheet(V2_SHEET_DICTIONARY)
    headers = ["字段", "业务含义", "来源/表字段", "编辑性", "格式/允许值", "空值意义", "覆盖影响"]
    _v2_header(ws, headers)
    rows = [
        ("part_id", "备件主键", "f_maintenance_line.part_id → dim_part.id", "只读", "整数", "异常需治理", "关系身份不随 PN 文本改变"),
        ("03 领用数量", "同单同备件已确认或更正的领用合计", "系统有效领用", "只读", "数量", "已在首行展示或无法匹配", "重新下载可刷新"),
        ("03 退回数量", "已返旧件 + 未使用退回 + 未分类实收", "系统有效实收", "只读", "数量", "已在首行展示或无法匹配", "不影响成本退货数量"),
        ("人工未税单位成本", "缺成本时的人工补价", "maintenance_manual_cost_override.unit_cost_ex_tax", "可编辑", "非负金额", "不创建 override", "覆盖该行成本人工证据"),
        ("计划回款金额", "合同期次计划金额", "maintenance_collection_milestone.planned_amount", "可编辑", "正数", "节点 incomplete", "更新计划节点并触发提醒复核"),
        ("最新累计实收", "已确认回款快照累计额", "maintenance_collection_snapshot.cumulative_amount", "只读", "金额", "未上报，不等于0", "仅影响展示和到款状态"),
        ("实体ID", "稳定写回身份", "各事实表主键", "只读", "UUID/字符串", "非法文件", "缺失或跨项目拒绝"),
        ("领用实体ID与领用单号", "区分已入库领用与真正的新领用", "maintenance_site_issue / maintenance_site_issue_line",
         "已有行保留实体ID", "相同 WBDD+PN+SN 已存在时保留实体ID在原行修改，切勿追加实体ID为空的副本",
         "真正的新领用请将领用单号留空自动编号（或使用尚未占用的单号）", "身份相同但内容不一致会拒绝并列出冲突差异"),
        ("领用地址", "实际领用地址（现场位置）", "maintenance_site_issue.site_location", "可编辑", "最多256字符；兼容地址/现场位置表头", "保留原值", "同单共用；不同新地址提示并保留原值"),
        ("地址操作", "明确设置或清空领用地址", "地址更新意图", "可编辑", "保留/设置/清空", "有值设置，空白保留", "清空只作用于地址，不影响领用明细"),
        ("收货地址（只读）", "03中本行关联需求单的收货地址", "f_maintenance_order.receiver_address", "只读参考",
         "按需求单跟单带出，不按项目推测", "原件未提供", "更正请到需求单，重新下载；此列不回写地址"),
    ]
    for row in rows:
        ws.append(row)
    _v2_finalize(ws, headers)


def _v2_readonly_sheet_hash(ws) -> str:
    rows = []
    for cells in ws.iter_rows(values_only=True):
        values = [_v2_hash_value(value) for value in cells]
        while values and values[-1] == "":
            values.pop()
        rows.append(values)
    while rows and not rows[-1]:
        rows.pop()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _v2_build_return_ledger(wb, db, project_id) -> str:
    from app.models.maintenance_doc_import import MaintenanceRkdReturnLine

    from app.services.maintenance_return_receipts import _project_demands

    demands = _project_demands(project_id).subquery()
    records = db.execute(select(MaintenanceRkdReturnLine, demands.c.raw_order_id, demands.c.order_no)
        .outerjoin(demands, demands.c.raw_order_id == MaintenanceRkdReturnLine.source_order_id)
        .where(MaintenanceRkdReturnLine.project_id == project_id,
               MaintenanceRkdReturnLine.line_status == "active")
        .order_by(MaintenanceRkdReturnLine.created_at, MaintenanceRkdReturnLine.rkd_line_id)).all()
    total = sum((row.qty for row, _, _ in records), Decimal(0))
    unassigned = sum((row.qty for row, key, _ in records if key is None), Decimal(0))
    ws = wb.create_sheet(V2_SHEET_RETURN_LEDGER)
    ws.append(["收货事实只读快照；Excel更正请到项目“领用与返还→返还登记与台账→返还收货Excel编辑”，免返不删除收货记录"])
    ws.append(["项目已返还数量", str(total) if total.is_finite() else "数量待核对"])
    ws.append(["未关联需求单数量", str(unassigned) if unassigned.is_finite() else "数量待核对"])
    by_demand = {}
    for row, current_id, order_no in records:
        if current_id:
            key = (row.source_order_id, order_no)
            by_demand[key] = by_demand.get(key, Decimal(0)) + Decimal(row.qty)
    for (_, order_no), qty in by_demand.items():
        ws.append(["需求单已返还", order_no or "来源需求单", str(qty)])
    ws.append([])
    # 登记人统一「账号（姓名）」；RKD 导入占位账号 rkd_import 等无显示名时原样保留（D-0025 不臆造）。
    registrant_names = _account_display_names(db, {row.created_by for row, _, _ in records})
    ws.append(["记录ID", "需求单", "PN", "描述", "数量", "件况", "收货时间", "来源", "来源单号", "备注", "登记人", "版本", "层级", "数量待审"])
    for row, current_id, order_no in records:
        ws.append([row.rkd_line_id, order_no or ("来源需求单" if current_id else "未关联需求单"), row.pn,
                   row.description, str(row.qty), row.test_result,
                   row.occurred_at.isoformat() if row.occurred_at else None,
                   "手工登记" if row.source == "manual" else "入库导入", row.head_no,
                   row.note, _account_with_name(row.created_by, registrant_names.get(row.created_by)), row.version,
                   "整机（计1台，附属明细不计数）" if row.receipt_kind == "machine" else "备件",
                   "待审（保留源小数）" if row.review_required else "否"])
    for cells in ws:
        for cell in cells:
            # Source PN/notes are plain text, never formulas in an exported file.
            if isinstance(cell.value, str):
                cell.data_type = "s"
    for column in "ABCDEFGHIJKLMN":
        ws.column_dimensions[column].width = 24
    ws.protection.sheet = True
    return _v2_readonly_sheet_hash(ws)
