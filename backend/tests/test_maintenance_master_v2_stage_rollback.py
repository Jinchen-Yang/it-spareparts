"""项目总表 V2 六张业务表的五段真实写入共享一个 HTTP 应用事务。"""

from datetime import date
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import event, select

from app.business_time import business_today
from app.db import SessionLocal
from app.models.maintenance import FMaintenanceLine, FProjectExpense
from app.models.maintenance_manager import MaintenanceCollectionMilestone
from app.models.maintenance_project import MaintenanceProjectContract
from app.models.maintenance_project_operations import (
    MaintenanceCollectionSnapshot,
    MaintenanceProjectExpenseAttribution,
    MaintenanceProjectWorkbookState,
    MaintenanceSiteIssueLine,
)
from app.services import maintenance_project_master_workbook as master
from tests.test_maintenance_expense_collection_workbook import _XLSX
from tests.test_maintenance_master_v2_original_receipt import _assert_snapshot
from tests.test_maintenance_project_master_v2_editable import _attribute_expense, _batch
from tests.test_maintenance_site_workbook_reauthorization import _case, _post
from tests.test_maintenance_site_workbook_reauthorization_transaction_crosscheck import (
    _business_snapshot,
)


_STAGES = (
    "_apply_v2_contracts",
    "_apply_v2_demand_costs",
    "_apply_v2_site_issues",
    "_apply_v2_expenses_and_receipts",
    "_apply_v2_milestones",
)
_EXPECTED = (
    Decimal("12345.67"), "整本回滚测试", Decimal("3.25"),
    (Decimal("600.00"), Decimal("600.00"), Decimal("600.50")),
    Decimal("725.50"),
)
_SHEET_UPDATES = {
    master.V2_SHEET_OVERVIEW: "contract_updates",
    master.V2_SHEET_PLAN: "plan_updates",
    master.V2_SHEET_PARTS: "line_updates",
    master.V2_SHEET_EXPENSE: "expense_updates",
    master.V2_SHEET_RECEIPTS: "collection_updates",
    master.V2_SHEET_SITE: "site_updates",
}


def _seed_expense(db, case):
    case.expense_id = f"bxd-{uuid4()}"
    expense = FProjectExpense(
        raw_line_id=case.expense_id, import_batch_id=_batch(db),
        bxd_no="BXD-EDIT-001", line_no=1, expense_date=date(2026, 8, 3),
        person="测试员", linked_sales_order_no="XSDD-EDIT-001",
        amount=Decimal("500.00"), tax_basis="ex",
        amount_ex_tax=Decimal("500.00"), amount_inc_tax=Decimal("565.00"),
    )
    db.add(expense)
    _attribute_expense(db, case, expense)
    db.commit()


def _prepare_workbook(case, *, only_sheet=None):
    edited = set(_SHEET_UPDATES) if only_sheet is None else {only_sheet}
    exported = case.client.get(case.route + ".xlsx", params={"sheets": ",".join(_SHEET_UPDATES)})
    assert exported.status_code == 200, exported.text
    book = load_workbook(BytesIO(exported.content))
    contract, note, quantity, (expense, _, received), planned = _EXPECTED
    if master.V2_SHEET_OVERVIEW in edited:
        overview = book[master.V2_SHEET_OVERVIEW]
        amount = next(row[1] for row in overview.iter_rows(max_col=2) if row[0].value == "合同总额（含税）")
        amount.value = contract
    # 夹具的 02、03、04、06 各有一条真实明细，按签名表头定位并保留行身份。
    for sheet, field, value in (
        (master.V2_SHEET_PLAN, "计划回款金额（含税）", planned),
        (master.V2_SHEET_PARTS, "备注", note),
        (master.V2_SHEET_EXPENSE, "未税金额", expense),
        (master.V2_SHEET_SITE, "领用数量", quantity),
    ):
        ws = book[sheet]
        columns = {cell.value: cell.column for cell in ws[1]}
        entity_id = ws.cell(2, columns["实体ID"]).value
        assert entity_id
        if sheet == master.V2_SHEET_PARTS:
            case.demand_id = int(entity_id)
        if sheet not in edited:
            continue
        if sheet == master.V2_SHEET_EXPENSE:
            assert entity_id == case.expense_id
            ws.cell(2, columns["操作"], "UPDATE")
        ws.cell(2, columns[field], value)
    case.month = business_today().replace(day=1)
    if master.V2_SHEET_RECEIPTS in edited:
        receipts = book[master.V2_SHEET_RECEIPTS]
        values = {"合同编号": "XSDD-EDIT-001", "报告月份": case.month.strftime("%Y-%m"),
                  "累计实收金额（含税）": received, "状态": "confirmed"}
        receipts.append([values.get(cell.value) for cell in receipts[1]])
    output = BytesIO()
    book.save(output)
    book.close()
    case.data = output.getvalue()
    preview = case.client.post(case.route + "/validate", files={"file": ("site-rights.xlsx", case.data, _XLSX)})
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert not plan["conflicts"]
    assert {key: n for key, n in plan["summary"].items() if n} == {
        _SHEET_UPDATES[sheet]: 1 for sheet in edited
    }, plan


def _facts(db, case):
    # 直接查列，避免从 Session identity map 读到尚未写进数据库的属性。
    return (
        db.scalar(select(MaintenanceProjectContract.amount_inc_tax).where(
            MaintenanceProjectContract.project_id == case.project_id)),
        db.scalar(select(FMaintenanceLine.line_note).where(FMaintenanceLine.id == case.demand_id)),
        db.scalar(select(MaintenanceSiteIssueLine.quantity).where(
            MaintenanceSiteIssueLine.issue_line_id == case.site_line_id)),
        (
            db.scalar(select(FProjectExpense.amount_ex_tax).where(
                FProjectExpense.raw_line_id == case.expense_id)),
            db.scalar(select(MaintenanceProjectExpenseAttribution.amount_ex_tax).where(
                MaintenanceProjectExpenseAttribution.expense_id == f"bxd:{case.expense_id}")),
            db.scalar(select(MaintenanceCollectionSnapshot.cumulative_amount).where(
                MaintenanceCollectionSnapshot.project_id == case.project_id,
                MaintenanceCollectionSnapshot.report_month == case.month,
                MaintenanceCollectionSnapshot.status == "confirmed")),
        ),
        db.scalar(select(MaintenanceCollectionMilestone.planned_amount).where(
            MaintenanceCollectionMilestone.milestone_id == case.milestone_id)),
    )


def _post_traced(case, monkeypatch, *, fail_after=None):
    apply = master.apply_project_master_v2
    transactions = []

    def observe(db, *args, **kwargs):
        # 只观察应用会话，排除登录与访问日志各自的提交。
        event.listen(db, "after_commit", lambda _: transactions.append("commit"))
        event.listen(db, "after_rollback", lambda _: transactions.append("rollback"))
        if fail_after is not None:
            stage = getattr(master, fail_after)

            def fail_after_write(*stage_args, **stage_kwargs):
                stage(*stage_args, **stage_kwargs)
                db.flush()
                end = _STAGES.index(fail_after) + 1
                assert _facts(db, case) == _EXPECTED[:end] + case.initial[end:]
                raise master.WorkbookError("injected_stage_failure", fail_after)

            patch.setattr(master, fail_after, fail_after_write)
        return apply(db, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(master, "apply_project_master_v2", observe)
        response = _post(case)
    return response, transactions


@pytest.mark.parametrize("stage", _STAGES)
def test_v2_stage_failure_rolls_back_whole_workbook_then_retries_once(db, monkeypatch, stage):
    with _case(db, monkeypatch, mixed=True) as case:
        _seed_expense(db, case)
        _prepare_workbook(case)
        with SessionLocal() as current:
            case.initial = _facts(current, case)
            assert case.initial[3] == (Decimal("500.00"), Decimal("500.00"), None)
            assert all(old != new for old, new in zip(case.initial, _EXPECTED, strict=True))
            revision = current.get(MaintenanceProjectWorkbookState, case.project_id).revision
        before = _business_snapshot()
        failed, transactions = _post_traced(case, monkeypatch, fail_after=stage)
        assert failed.status_code == 422, failed.text
        assert failed.json()["detail"]["code"] == "injected_stage_failure"
        assert failed.json()["detail"]["message"] == stage
        assert transactions == ["rollback"]
        assert _business_snapshot() == before

        first, transactions = _post_traced(case, monkeypatch)
        assert first.status_code == 200, first.text
        assert first.json()["replayed"] is False
        assert transactions == ["commit"]
        with SessionLocal() as current:
            assert _facts(current, case) == _EXPECTED
            assert current.get(MaintenanceProjectWorkbookState, case.project_id).revision == revision + 1
            _assert_snapshot(current, project=case, first=first.json(), requires_amount=True)

        committed = _business_snapshot()
        replay = _post(case)
        assert replay.status_code == 200, replay.text
        assert replay.json() == {**first.json(), "replayed": True}
        assert _business_snapshot() == committed


def _by_sheet(facts):
    contract, note, quantity, (expense, attribution, received), planned = facts
    return {
        master.V2_SHEET_OVERVIEW: contract,
        master.V2_SHEET_PLAN: planned,
        master.V2_SHEET_PARTS: note,
        master.V2_SHEET_EXPENSE: (expense, attribution),
        master.V2_SHEET_RECEIPTS: received,
        master.V2_SHEET_SITE: quantity,
    }


@pytest.mark.parametrize("sheet", tuple(_SHEET_UPDATES), ids=tuple(_SHEET_UPDATES.values()))
def test_v2_single_sheet_change_advances_revision_once(db, monkeypatch, sheet):
    with _case(db, monkeypatch, mixed=True) as case:
        _seed_expense(db, case)
        _prepare_workbook(case, only_sheet=sheet)
        with SessionLocal() as current:
            before = _by_sheet(_facts(current, case))
            revision = current.get(MaintenanceProjectWorkbookState, case.project_id).revision
        changed = _by_sheet(_EXPECTED)[sheet]
        assert before[sheet] != changed

        response = _post(case)
        assert response.status_code == 200, response.text
        with SessionLocal() as current:
            assert _by_sheet(_facts(current, case)) == {**before, sheet: changed}
            assert current.get(MaintenanceProjectWorkbookState, case.project_id).revision == revision + 1
