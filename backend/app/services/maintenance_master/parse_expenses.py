"""V2 报销事实核验及变更意图。"""

from __future__ import annotations

import hashlib
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import FProjectExpense
from app.services import maintenance_expense_collection_workbook as ec
from app.services.maintenance_expense_collection_workbook import TAX_RATE, WorkbookError
from app.services.maintenance_master.contracts import _writable_contract_nos
from app.services.maintenance_master.export_lines import _v2_expense_row_values
from app.services.maintenance_master.formatting import _is_example_row
from app.services.maintenance_master.layout import (
    V2_BASE_COLUMN,
    V2_EXPENSE_BASE_FIELDS,
    V2_SHEET_EXPENSE,
)
from app.services.maintenance_master.merge import (
    _V2MergeContext,
    _v2_merge_row,
    _v2_server_row_changed,
)
from app.services.maintenance_master.scope import _expected_expense_ids
from app.services.maintenance_workbook_v2_values import (
    _cell,
    _parse_v2_row_base_token,
    _v2_date,
    _v2_decimal,
)


def _v2_parse_expenses(
    db: Session, project_id: str, ws, merge: _V2MergeContext,
) -> tuple[list[ec.ExpenseUpdate], list[str], set[str]]:
    """04 解析（V2.7）：操作列（空/CREATE/UPDATE/VOID）+ 空白实体ID 手工新增
    （27c95fa 既有语义，实体ID 空 + 费用单号/明细序号必填 → CREATE）。

    返回 (updates, void_raw_line_ids, present_ids)；present_ids 是文件中出现
    实体ID 的全部行（含未触碰行），供缺行=作废的对账使用。
    """
    headers = [str(cell.value or "") for cell in ws[1]]
    index = {name: i for i, name in enumerate(headers)}
    required = {"操作", "实体ID", V2_BASE_COLUMN}
    if not required.issubset(index):
        raise WorkbookError("template_version_mismatch",
                            "04_费用报销列定义不是当前 V2.7 版本，请重新下载当前项目总表")
    # Expense mutation requires a current, unshared contract identity.  Stable
    # row ownership itself is checked against expense attribution below.
    contract_nos = _writable_contract_nos(db, project_id)
    expected_expense_ids = set(_expected_expense_ids(db, project_id))
    out: list[ec.ExpenseUpdate] = []
    voids: list[str] = []
    present_ids: set[str] = set()
    manual_expense_ids: dict[str, int] = {}
    for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not row or all(value in (None, "") for value in row):
            continue
        if _is_example_row(row):
            continue
        operation = str(_cell(row, index, "操作") or "").strip().upper()
        if operation and operation not in {"VOID", "UPDATE", "CREATE"}:
            raise WorkbookError("invalid_operation",
                                f"第 {row_no} 行操作只能是 VOID、UPDATE、CREATE 或留空")
        raw_id = str(_cell(row, index, "实体ID") or "").strip()
        if raw_id:
            present_ids.add(raw_id)
        bxd_no = str(_cell(row, index, "费用单号") or "").strip() or None
        raw_line_no = _cell(row, index, "明细序号")
        line_no = None
        if raw_line_no not in (None, ""):
            try:
                line_no = int(raw_line_no)
            except (TypeError, ValueError):
                raise WorkbookError("invalid_line_no", f"第 {row_no} 行明细序号必须是整数")
            if line_no < 1:
                raise WorkbookError("invalid_line_no", f"第 {row_no} 行明细序号必须大于 0")
        contract_no = str(_cell(row, index, "维保销售订单（归集键）") or "").strip() or None
        if contract_no not in contract_nos:
            raise WorkbookError(
                "contract_not_found",
                f"第 {row_no} 行维保销售订单 {contract_no or ''!r} 不属于本项目",
            )
        amount = _v2_decimal(
            _cell(row, index, "未税金额"),
            row_no=row_no,
            label="未税金额",
            allow_negative=True,
        )
        inc = (amount * (Decimal("1") + TAX_RATE)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if amount is not None else None
        exported_basis = str(_cell(row, index, "金额口径") or "").strip()
        expense_date = (_v2_date(_cell(row, index, "报销日期"), row_no=row_no, label="报销", epoch=ws.parent.epoch)
                        if _cell(row, index, "报销日期") not in (None, "") else None)
        is_create = False
        expense = None
        if raw_id:
            if raw_id not in expected_expense_ids:
                # 跨项目/伪造实体先于基线解码拒绝（与 03/06 同序）。
                raise WorkbookError(
                    "expense_not_in_project",
                    f"第 {row_no} 行报销事实不属于本项目，请重新下载")
            expense = db.scalar(select(FProjectExpense).where(FProjectExpense.raw_line_id == raw_id))
            if expense is None:
                raise WorkbookError("expense_not_found", f"第 {row_no} 行报销事实已不存在，请重新下载")
            baseline = _parse_v2_row_base_token(
                _cell(row, index, V2_BASE_COLUMN), sheet="04_费用报销",
                entity_id=raw_id, row_no=row_no)
            server_values = _v2_expense_row_values(expense, "")
            row_label = str(server_values.get("费用单号") or raw_id)
            if operation == "VOID":
                if _v2_server_row_changed(
                        server_values=server_values, baseline=baseline,
                        fields=V2_EXPENSE_BASE_FIELDS):
                    if merge.record_row_conflict(
                            sheet="04_费用报销", row_label=row_label,
                            entity_id=raw_id, action="VOID（整行作废）"):
                        merge.guard(sheet=V2_SHEET_EXPENSE, entity_id=raw_id,
                                    row_label=row_label, values=server_values,
                                    fields=V2_EXPENSE_BASE_FIELDS)
                        voids.append(raw_id)
                    continue
                merge.guard(sheet=V2_SHEET_EXPENSE, entity_id=raw_id,
                            row_label=row_label, values=server_values,
                            fields=V2_EXPENSE_BASE_FIELDS)
                voids.append(raw_id)
                continue
            merged_row = _v2_merge_row(
                    sheet="04_费用报销", row_label=row_label, entity_id=raw_id,
                    row=row, index=index, base_fields=V2_EXPENSE_BASE_FIELDS,
                    server_values=server_values, baseline=baseline, ctx=merge)
            if merged_row is None:
                continue
            # 下游 ExpenseUpdate 两侧都得吃 rebase 值：既内联读 row（报销人 / 报销类别 /
            # 费用分类 / 事由 / 流程状态 / 备注），又用**合并之前**解析出来的局部量
            # （amount / inc / expense_date）。不重解析就会拿导出时的旧值静默盖掉他人
            # 改动（D-02，2026-09-08 审查 P1）。
            #
            # 故意**不**重跑 contract_no 的 contract_not_found 校验：rebase 出的归集键
            # 就是库里现存的值，写回去是 no-op；重跑它反而会新增一种 422——导出之后这条
            # 报销被挪到了当前不可写的 XSDD，用户只改备注也会被顶回来。
            # VOID 分支在上面 continue，CREATE 分支在 else 里（没有基线可 rebase），
            # 两者都走不到这里。
            row = merged_row
            amount = _v2_decimal(
                _cell(row, index, "未税金额"), row_no=row_no,
                label="未税金额", allow_negative=True)
            inc = (amount * (Decimal("1") + TAX_RATE)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            ) if amount is not None else None
            expense_date = (_v2_date(_cell(row, index, "报销日期"), row_no=row_no,
                                     label="报销")
                            if _cell(row, index, "报销日期") not in (None, "") else None)
            merge.guard(sheet=V2_SHEET_EXPENSE, entity_id=raw_id,
                        row_label=row_label, values=server_values,
                        fields=V2_EXPENSE_BASE_FIELDS)
        else:
            if not bxd_no or line_no is None:
                raise WorkbookError(
                    "missing_expense_identity",
                    f"第 {row_no} 行手工新增报销必须填写费用单号和明细序号",
                )
            if expense_date is None:
                raise WorkbookError("missing_expense_date", f"第 {row_no} 行手工新增报销必须填写报销日期")
            if amount is None:
                raise WorkbookError("missing_amount", f"第 {row_no} 行手工新增报销必须填写未税金额")
            scope = hashlib.sha1(contract_no.encode("utf-8")).hexdigest()[:8]
            raw_id = f"{bxd_no[:40]}#{line_no}@{scope}"
            # 同文件内重复的费用单号+序号推导相同 raw_id，apply 期双 INSERT
            # 撞唯一键（与 06 同类，解析期拒绝）。
            prior_row = manual_expense_ids.get(raw_id)
            if prior_row is not None:
                raise WorkbookError(
                    "duplicate_expense_row",
                    f"04_费用报销第 {row_no} 行与第 {prior_row} 行重复"
                    "（同费用单号+明细序号），请删除重复行后重传")
            manual_expense_ids[raw_id] = row_no
            expense = db.scalar(select(FProjectExpense).where(FProjectExpense.raw_line_id == raw_id))
            is_create = expense is None

        if not is_create and expense.amount_ex_tax is not None and amount == expense.amount_ex_tax:
            amount = inc = None
        if is_create:
            if exported_basis not in {"", "default_ex", "ex"}:
                raise WorkbookError(
                    "invalid_tax_basis",
                    f"第 {row_no} 行新增报销仅支持未税金额口径",
                )
            tax_basis = "ex"
        else:
            tax_basis = expense.tax_basis or "ex"
            if exported_basis and exported_basis != tax_basis:
                raise WorkbookError(
                    "readonly_tax_basis_changed",
                    f"第 {row_no} 行金额口径是来源只读字段，请重新下载后仅修改未税金额",
                )
        out.append(ec.ExpenseUpdate(
            raw_line_id=raw_id, is_create=is_create,
            bxd_no=bxd_no, line_no=line_no,
            expense_date=expense_date,
            person=str(_cell(row, index, "报销人员") or "").strip() or None,
            expense_type=str(_cell(row, index, "报销类别") or "").strip() or None,
            fee_category=str(_cell(row, index, "费用分类") or "").strip() or None,
            reason=str(_cell(row, index, "支出事由") or "").strip() or None,
            contract_no=contract_no,
            amount_ex_tax=amount,
            amount_inc_tax=inc,
            tax_basis=tax_basis,
            data_status=str(_cell(row, index, "流程状态") or "").strip() or None,
            remark=str(_cell(row, index, "备注") or "").strip() or None,
        ))
    return out, voids, present_ids
