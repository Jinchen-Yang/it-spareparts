"""从项目总表原入口验证抽取前的查询、行基线和 03 回填契约。"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from openpyxl import Workbook
from pydantic import SecretStr

from app.config import get_settings
from app.models.dimensions import DimPart, PartAlias
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.services import maintenance_project_master_workbook as master
from tests.test_maintenance_project_master_v2_editable import _make_project_with_line
from tests.test_maintenance_return_metrics import _issue, _receipt
from tests.test_maintenance_return_receipts_api import _wbdd
from tests.test_maintenance_return_sheet import _line
from tests.test_site_issue_v2_api import _project


def test_standard_pn_precedes_case_sensitive_active_alias(db):
    standard, target = DimPart(pn_std="PN-A"), DimPart(pn_std="PN-B")
    db.add_all([standard, target])
    db.flush()
    db.add_all([
        PartAlias(pn_raw="pn-a", pn_std="PN-B", part_id=target.id, status="active"),
        PartAlias(pn_raw="old", pn_std="PN-A", part_id=standard.id, status="active"),
        PartAlias(pn_raw="review", pn_std="PN-B", part_id=target.id, status="pending"),
    ])
    db.flush()
    assert master._exact_part_for_pn(db, " pn-a ") is standard
    assert master._exact_part_for_pn(db, "review") is None

    standard.status, standard.merged_into_id = "merged", target.id
    db.flush()
    assert master._exact_part_for_pn(db, " pn-a ") is target
    assert master._exact_part_for_pn(db, "PN-A") is None
    assert master._exact_part_for_pn(db, "old") is None


def test_assigned_lines_intersect_scope_and_window_before_ordering(db):
    project, part, first, a = _make_project_with_line(db)
    other = _project(db, project_id="other-project")
    twin = _wbdd(db, project=project, order_no=first.order_no)
    later = _wbdd(db, project=project)
    hidden = _wbdd(db, project=other)
    start, end = date(2026, 8, 1), date(2026, 8, 2)
    first.order_date = twin.order_date = hidden.order_date = start
    later.order_date = end
    b = _line(db, twin, part, "1", line_no=1)
    c = _line(db, first, part, "1", line_no=2)
    d = _line(db, later, part, "1")
    _line(db, hidden, part, "1")
    _line(db, first, part, "1").is_active = False
    db.flush()

    def rows(*, allowed=None, window=(start, end), export=False, pid=project.project_id):
        return db.execute(master.assigned_lines_query(
            project_id=pid, window=window, allowed_project_ids=allowed, export_order=export,
        )).all()

    pid = project.project_id
    assert rows(allowed=set()) == []
    assert rows(allowed={other.project_id}) == []
    assert rows(window=(end, end)) == [(d, later, pid)]
    # 网页同日同号按行号排，导出先按原单身份排，保留同单连续性。
    assert rows() == [(d, later, pid), (a, first, pid), (b, twin, pid), (c, first, pid)]
    assert rows(pid=None, allowed={pid}, export=True) == [
        (a, first, pid), (c, first, pid), (b, twin, pid), (d, later, pid),
    ]


def test_v2_row_token_matches_fixed_legacy_bytes_and_binds_entity(monkeypatch):
    monkeypatch.setattr(get_settings(), "maintenance_manifest_active_key_id", "fixture")
    monkeypatch.setattr(get_settings(), "maintenance_manifest_active_hmac_key", SecretStr("w" * 32))
    values = {
        "需求数量": Decimal("12.500"), "SN": None, "制单日期": datetime(2026, 12, 24, 15),
        "备注": " 甲 ", "启用": False,
    }
    # 按 c080aab6 的规范 JSON 与签名域独立计算，签发和回读不能同时漂移。
    token = (
        '{"key_id":"fixture","payload":{"base":{"SN":"","制单日期":"2026-12-24",'
        '"启用":"False","备注":" 甲 ","需求数量":"12.5"},"entity":"42","sheet":"03_备件明细"},'
        '"signature":"cb2a88dc10cc1a11e84138cb3137fd98d2964a46431760d60227ce768a7aff84"}'
    )
    sheet = "03_备件明细"
    assert master._v2_row_base_token(sheet=sheet, entity_id=42, values=values) == token
    assert master._v2_row_base_hash(values, tuple(values)) == (
        "ca72cbeb1732b9ff022c2b4f6ef7f24f90bcdef0acbb690f49ec99aabfe80020"
    )
    assert master._parse_v2_row_base_token(token, sheet=sheet, entity_id=42, row_no=7) == {
        "需求数量": "12.5", "SN": "", "制单日期": "2026-12-24", "备注": " 甲 ", "启用": "False",
    }
    for raw, entity in [(token, 43), (token.replace("12.5", "13.5"), 42)]:
        with pytest.raises(master.WorkbookError, match="第 7 行") as exc:
            master._parse_v2_row_base_token(raw, sheet=sheet, entity_id=entity, row_no=7)
        assert exc.value.code == "invalid_concurrency_token"


def test_v2_excel_month_amount_and_demand_precision():
    assert master._v2_date(" 2026-2 ", row_no=3, label="月份") == date(2026, 2, 1)
    assert master._v2_decimal("1,234.565", row_no=3, label="金额") == Decimal("1234.57")
    assert master._v2_decimal(
        "1,234.565", row_no=3, label="需求数量", demand_quantity=True,
    ) == Decimal("1234.565")
    with pytest.raises(master.WorkbookError) as exc:
        master._v2_decimal("", row_no=3, label="金额", required=True)
    assert exc.value.code == "missing_amount"


def test_parts_actuals_skip_missing_identities_and_noncontiguous_repeats(db):
    project, part, order, line = _make_project_with_line(db)
    key = order.raw_order_id
    _issue(db, project, part, "5", source_order_id=key)
    _receipt(db, project, part, "1.25", source_order_id=key).return_type = "unused"
    _receipt(db, project, part, "0.5", source_order_id=key)  # 未分类
    _receipt(db, project, None, "90", pn=part.pn_std, source_order_id=key)
    _receipt(db, project, part, "80")
    db.flush()

    # 缺少身份的行只作为渲染输入，不在库中构造违反非空约束的事实。
    def detail(row_id, source=order, part_id=part.id):
        row = FMaintenanceLine(id=row_id, pn_std=part.pn_std, part_id=part_id)
        return row, source, project.project_id

    lines = [
        detail(101, FMaintenanceOrder(order_no=order.order_no)),
        detail(102, part_id=None),
        (line, order, project.project_id),
        detail(103, FMaintenanceOrder(order_no=order.order_no, raw_order_id="another")),
        detail(104),
    ]
    book = Workbook()
    master._v2_build_parts(book, db, project.project_id, lines)
    rows = book["03_备件明细"].values
    headers = next(rows)
    columns = [headers.index(name) for name in ("领用数量", "退回数量")]
    assert [tuple(row[i] for i in columns) for row in list(rows)[:len(lines)]] == [
        (None, None), (None, None), (5, Decimal("1.75")), (0, 0), (None, None),
    ]
