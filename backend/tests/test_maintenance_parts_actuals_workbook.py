"""项目总表 03 下载与回传，按需求单和备件回填系统领用、退回实数。"""
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.config import get_settings
from app.models.dimensions import DimPart
from app.services import maintenance_project_master_workbook as master
from tests.test_maintenance_master_v2_editor_permissions import (
    _download,
    _manager_client,
    _upload,
    _validate,
)
from tests.test_maintenance_project_master_v2_editable import _make_project_with_line
from tests.test_maintenance_return_metrics import _issue, _receipt
from tests.test_maintenance_return_receipts_api import _wbdd
from tests.test_maintenance_return_sheet import _line


def _parts_book(client, project_id, *, single):
    response = (
        client.get(
            f"/api/maintenance/projects/stable/{project_id}/master-workbook.xlsx",
            params={"sheets": "03_备件订单"},
        )
        if single else _download(client, project_id)
    )
    assert response.status_code == 200, response.text[:300]
    book = load_workbook(BytesIO(response.content))
    assert ("06_领用返还" in book.sheetnames) is not single
    return book


@pytest.mark.parametrize("single", [False, True], ids=["full", "parts-only"])
def test_parts_download_fills_current_actuals_once_per_order_and_part(db, monkeypatch, single):
    monkeypatch.setattr(get_settings(), "maintenance_project_master_v2_enabled", True)
    project, part, order, line = _make_project_with_line(
        db, qty=Decimal(10), return_qty=Decimal(2),
    )
    order.head_shipped_qty = order.head_returned_qty = 98
    line.consumed_qty = line.returned_qty = 99
    line.serial_numbers = "SN-A"
    _line(db, order, part, "3", line_no=2, pn_std=part.pn_std, serial_numbers="SN-B", return_qty=1)
    other = DimPart(pn_std=f"{part.pn_std}-OTHER")
    db.add(other)
    db.flush()
    _line(db, order, other, "7", line_no=3, pn_std=other.pn_std)
    key = order.raw_order_id
    _issue(db, project, part, "5", source_order_id=key, no_return=False)
    _issue(db, project, part, "1", source_order_id=key, status="corrected", no_return=True)
    _issue(db, project, part, "80", source_order_id=key, status="draft")
    _issue(db, project, part, "70", source_order_id=key, active=False)
    _issue(db, project, part, "60")
    _receipt(db, project, part, "2", source_order_id=key).return_type = "replaced"
    _receipt(db, project, part, "1", source_order_id=key).return_type = "unused"
    _receipt(db, project, part, "1", source_order_id=key)  # 未分类实收也计入退回数量
    _receipt(db, project, part, "50", source_order_id=key, status="voided")
    _receipt(db, project, part, "40")
    # 同一显示单号、同 PN，但原始需求单 ID 不同，不能串单。
    second = _wbdd(db, project=project, order_no=order.order_no)
    _line(db, second, part, "8", line_no=1, pn_std=part.pn_std)
    _issue(db, project, part, "3", source_order_id=second.raw_order_id)
    _receipt(db, project, part, "1", source_order_id=second.raw_order_id)
    client = _manager_client(db, project)

    book = _parts_book(client, project.project_id, single=single)
    sheet = book["03_备件明细"]
    assert [cell.value for cell in sheet[1][:15]] == [
        "操作", "维保单号", "制单日期", "XSDD", "需求类型", "仓库", "销售人员", "业务类型",
        "PN", "描述", "需求数量", "领用数量", "退回数量", "SN", "退货数量",
    ]
    assert [cell.value for cell in sheet[2][10:15]] == [10, 6, 4, "SN-A", 2]
    assert [cell.value for cell in sheet[3][10:15]] == [3, None, None, "SN-B", 1]
    assert [cell.value for cell in sheet[4][10:13]] == [7, 0, 0]
    assert [cell.value for cell in sheet[5][10:13]] == [8, 3, 1]
    assert sum(c.value for c in sheet["K"] if c.data_type == "n" and c.value is not None) == 28
    assert sheet["L1"].fill.fgColor == sheet["M1"].fill.fgColor == sheet["B1"].fill.fgColor
    assert sheet["K1"].fill.fgColor == sheet["N1"].fill.fgColor == sheet["O1"].fill.fgColor
    assert sheet["L1"].fill.fgColor != sheet["K1"].fill.fgColor
    headers = {cell.value: cell.column_letter for cell in sheet[1]}
    for name in ("实体ID", "备件主键", "只读哈希", "基线令牌"):
        assert sheet.column_dimensions[headers[name]].hidden
    for name in ("领用数量", "退回数量", "成本缺失类型", "可补价", "备注"):
        assert not sheet.column_dimensions[headers[name]].hidden


@pytest.mark.parametrize("mutation", [
    "L2", "M2", "M3", "M4", "formula-M3", "formula-M4", "example",
    "duplicate-header", "drop-L", "drop-M", "drop-both",
])
def test_parts_upload_rejects_tampered_actuals_without_writing_facts(db, monkeypatch, mutation):
    monkeypatch.setattr(get_settings(), "maintenance_project_master_v2_enabled", True)
    project, part, order, line = _make_project_with_line(db, qty=Decimal(10))
    _line(db, order, part, "3", line_no=2, pn_std=part.pn_std)
    issue = _issue(db, project, part, "5", source_order_id=order.raw_order_id, no_return=False)
    receipt = _receipt(db, project, part, "2", source_order_id=order.raw_order_id)
    client = _manager_client(db, project)
    book = _parts_book(client, project.project_id, single=True)
    sheet = book["03_备件明细"]
    sheet["K2"] = 12  # 同一回传中的合法修改也应回滚。
    if mutation == "duplicate-header":
        sheet.cell(1, sheet.max_column + 1, "领用数量")
    elif mutation.startswith("formula-"):
        # 重复行和预留新增行本应留空。openpyxl 写入的公式没有缓存结果。
        cell = sheet[mutation.removeprefix("formula-")]
        assert cell.value is None
        cell.value = "=1+2"
    elif mutation == "example":
        sheet["L2"] = "示例"
    elif mutation == "drop-both":
        sheet.delete_cols(12, 2)
    elif mutation.startswith("drop-"):
        sheet.delete_cols(sheet[mutation[-1] + "1"].column)
    else:
        sheet[mutation] = 99  # 包括给同单同 PN 的第二行补填原本为空的退回数量。
    for submit in (_validate, _upload):
        rejected = submit(client, project.project_id, book)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"]["code"] == "readonly_cell_modified"
    db.expire_all()
    assert (line.qty, issue.quantity, receipt.qty) == (10, 5, 2)


@pytest.mark.parametrize("changed_in", ["database", "workbook", "edit-relinked", "copied-to-site"])
def test_full_workbook_distinguishes_relinked_issue_from_tampered_reference(db, monkeypatch, changed_in):
    monkeypatch.setattr(get_settings(), "maintenance_project_master_v2_enabled", True)
    project, part, order, line = _make_project_with_line(db, qty=Decimal(10))
    second = _wbdd(db, project=project)
    _line(db, second, part, "8", line_no=1, pn_std=part.pn_std)
    issue = _issue(db, project, part, "5", source_order_id=order.raw_order_id, no_return=False)
    issue.demand_order_no = order.order_no
    client = _manager_client(db, project)
    book = _parts_book(client, project.project_id, single=False)
    site = book["06_领用返还"]
    columns = {cell.value: cell.column for cell in site[1]}
    # 只操作与真实领用行 ID 对应的单元格，跳过 06 的示例行。
    reference, = (
        site.cell(row, columns["关联需求单号"])
        for row in range(2, site.max_row + 1)
        if site.cell(row, columns["实体ID"]).value == issue.issue_line_id
    )
    assert reference.value == order.order_no
    parts = book["03_备件明细"]
    assert (parts["L2"].value, parts["L3"].value) == (5, 0)
    parts["N2"] = "SN-UPDATED"
    if changed_in == "workbook":
        reference.value = second.order_no
        for submit in (_validate, _upload):
            rejected = submit(client, project.project_id, book)
            assert rejected.status_code == 422, rejected.text
            assert rejected.json()["detail"]["code"] == "readonly_field_changed"
        db.expire_all()
        assert line.serial_numbers is None
        assert (issue.source_order_id, issue.demand_order_no) == (order.raw_order_id, order.order_no)
        return

    if changed_in == "copied-to-site":
        response = client.get(
            f"/api/maintenance/projects/stable/{project.project_id}/master-workbook.xlsx",
            params={"sheets": master.SHEET_SITE},
        )
        assert response.status_code == 200
        book = load_workbook(BytesIO(response.content))
        target = book[master.V2_SHEET_SITE]
        for cell in site[reference.row]:
            target[cell.coordinate].value = cell.value
    if changed_in == "edit-relinked":
        site.cell(reference.row, columns["备注"], "旧关联下的编辑")
    issue.source_order_id, issue.demand_order_no = second.raw_order_id, second.order_no
    db.commit()
    checked = _validate(client, project.project_id, book)
    if changed_in in ("edit-relinked", "copied-to-site"):
        assert checked.status_code == 422, checked.text
        assert checked.json()["detail"]["code"] == "readonly_field_changed"
        return
    assert checked.status_code == 200, checked.text
    applied = _upload(client, project.project_id, book)
    assert applied.status_code == 200, applied.text
    db.expire_all()
    assert line.serial_numbers == "SN-UPDATED"
    assert (issue.source_order_id, issue.demand_order_no) == (second.raw_order_id, second.order_no)
    refreshed = _parts_book(client, project.project_id, single=False)["03_备件明细"]
    assert (refreshed["L2"].value, refreshed["L3"].value) == (0, 5)


def test_parts_upload_preserves_newer_actuals_and_adjacent_editable_fields(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "maintenance_project_master_v2_enabled", True)
    project, part, order, line = _make_project_with_line(db, qty=Decimal(10))
    issue = _issue(db, project, part, "5", source_order_id=order.raw_order_id, no_return=False)
    receipt = _receipt(db, project, part, "2", source_order_id=order.raw_order_id)
    receipt.return_type = "unused"
    client = _manager_client(db, project)
    book = _parts_book(client, project.project_id, single=True)
    sheet = book["03_备件明细"]
    assert [cell.value for cell in sheet[2][10:13]] == [10, 5, 2]
    # 下载后领用和实收均有更正。原文件内未动过的参考值不能阻断合法编辑，也不能覆盖新实数。
    issue.quantity = Decimal(6)
    receipt.qty = Decimal(4)
    db.commit()
    sheet["K2"], sheet["N2"], sheet["O2"] = 12, "SN-NEW", 3
    checked = _validate(client, project.project_id, book)
    assert checked.status_code == 200, checked.text
    applied = _upload(client, project.project_id, book)
    assert applied.status_code == 200, applied.text
    assert applied.json()["line_updates"] == 1
    db.expire_all()
    assert (line.qty, line.serial_numbers, line.return_qty) == (12, "SN-NEW", 3)
    assert (issue.quantity, receipt.qty, receipt.return_type) == (6, 4, "unused")
    refreshed = _parts_book(client, project.project_id, single=False)["03_备件明细"]
    assert [cell.value for cell in refreshed[2][10:15]] == [12, 6, 4, "SN-NEW", 3]


def test_legacy_parts_download_without_actuals_can_still_update_sn_and_cost_return(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "maintenance_project_master_v2_enabled", True)
    project, part, order, line = _make_project_with_line(db, qty=Decimal(10))
    receipt = _receipt(db, project, part, "1.25", source_order_id=order.raw_order_id)
    client = _manager_client(db, project)
    book = _parts_book(client, project.project_id, single=True)
    sheet = book[master.V2_SHEET_PARTS]
    assert sheet["M2"].value == 1.25
    # 还原旧下载签名和列序，而非删掉新版文件的两列绕过校验。
    columns = {cell.value: cell.column for cell in sheet[1]}
    token = sheet.cell(2, columns[master.V2_BASE_COLUMN])
    base = master._parse_v2_row_base_token(
        token.value, sheet=sheet.title, entity_id=line.id, row_no=2)
    base.pop(master.V2_PART_ACTUAL_HASH)
    token.value = master._v2_row_base_token(sheet=sheet.title, entity_id=line.id, values=base)
    sheet.delete_cols(12, 2)
    sheet["L2"], sheet["M2"] = "SN-OLD", 2
    response = _upload(client, project.project_id, book)
    assert response.status_code == 200, response.text
    db.expire_all()
    assert (line.serial_numbers, line.return_qty, receipt.qty) == ("SN-OLD", 2, Decimal("1.25"))
