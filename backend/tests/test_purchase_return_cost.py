from datetime import date, datetime
from decimal import Decimal

from openpyxl import load_workbook
import pytest

from app.services.warehouse_analytics_import import apply_warehouse_workbook, parse_warehouse_workbook
from tests.boss_board_helpers import client_for
from tests.test_warehouse_analytics_import import DIRECT_HEADERS, direct_book, doc, follow

API = "/api/purchases/analytics/return-costs?year=2026"


def test_template_cost_counts_each_effective_source_once_and_excludes_unknown(db, tmp_path):
    def first_day(day, number, line, status, amount):
        row = doc(number=number, ident=number, line=line)
        row[2] = day
        row[4] = status
        return row + [amount]

    january, february = date(2026, 1, 1), date(2026, 2, 1)
    path = direct_book(tmp_path / "direct.xlsx", [
        first_day(january, "R1", "L1", "已生效", "32.45"),
        follow("L2") + [None],
        first_day(january, "R2", "L3", "已生效", None),
        first_day(january, "RX", "LX", "已取消", "1000.00"),
        first_day(february, "R3", "L4", "已生效", 0),
    ], headers=[*DIRECT_HEADERS, "退货成本金额"])
    book = load_workbook(path)
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.insert_rows(1)
    for i, label in enumerate([*DIRECT_HEADERS, "退货成本金额"], 1):
        sheet.cell(1, i, {
            "退货单号(必填)": "SeqNo", "数据ID(不可修改)": "ObjectId",
            "修改时间(必填)": "ModifiedTime", "数据状态": "Status",
            "退货明细.数据ID(不可修改)": "detail.ObjectId", "退货成本金额": "F0000021",
        }.get(label, f"field_{i}"))
    book.save(path)
    book.close()

    parsed = parse_warehouse_workbook(path)
    assert parsed["direct"][0].head["return_cost_amount"] == Decimal("32.45")
    assert len(parsed["direct"][0].lines) == 2
    apply_warehouse_workbook(db, parsed)
    assert apply_warehouse_workbook(db, parsed)["unchanged"] == 4
    db.commit()

    client = client_for(db, username="return-boss", role="boss", overrides={"data_purchase_cost": True})
    result = client.get(API)
    assert result.status_code == 200, result.text
    assert result.json()["items"] == [
        {"month": "2026-01", "cost_amount": "32.45", "orders": 2, "missing_amount_orders": 1},
        {"month": "2026-02", "cost_amount": "0.00", "orders": 1, "missing_amount_orders": 0},
    ]
    restricted = client_for(db, username="return-restricted", role="boss",
                            overrides={"data_purchase_cost": False})
    assert restricted.get(API).status_code == 403


def test_an_old_export_can_be_enriched_without_forgetting_cost(db, tmp_path):
    headers = [*DIRECT_HEADERS, "退货成本金额"]
    old_path = direct_book(tmp_path / "old.xlsx", [doc()])
    new_path = direct_book(tmp_path / "new.xlsx", [doc() + ["28.50"]], headers=headers)
    old = parse_warehouse_workbook(old_path)
    new = parse_warehouse_workbook(new_path)
    assert apply_warehouse_workbook(db, old)["inserted"] == 1
    assert apply_warehouse_workbook(db, new)["updated"] == 1
    assert apply_warehouse_workbook(db, old)["unchanged"] == 1
    old_later = direct_book(tmp_path / "later.xlsx", [doc(when=datetime(2026, 1, 6))])
    assert apply_warehouse_workbook(db, parse_warehouse_workbook(old_later))["updated"] == 1
    db.commit()
    client = client_for(db, username="return-cost-after-old", role="boss",
                        overrides={"data_purchase_cost": True})
    assert client.get(API).json()["items"][0]["cost_amount"] == "28.50"

    # The source date may advance in a legacy extract that lacks the cost column.
    # A full extract at that same new version can still replace the older cost.
    current = datetime(2026, 1, 6)
    complete = direct_book(tmp_path / "complete.xlsx", [doc(when=current) + ["15.12"]], headers=headers)
    assert apply_warehouse_workbook(db, parse_warehouse_workbook(complete))["updated"] == 1
    db.commit()
    assert client.get(API).json()["items"][0]["cost_amount"] == "15.12"

    # A conflicting value from an already observed source version is rejected.
    conflict = direct_book(tmp_path / "conflict.xlsx", [doc(when=current) + [None]], headers=headers)
    with pytest.raises(ValueError, match="同一源修改时间"):
        apply_warehouse_workbook(db, parse_warehouse_workbook(conflict))

    explicit_blank = direct_book(
        tmp_path / "empty.xlsx", [doc(when=datetime(2026, 1, 7)) + [None]], headers=headers,
    )
    assert apply_warehouse_workbook(db, parse_warehouse_workbook(explicit_blank))["updated"] == 1
    db.commit()
    item = client.get(API).json()["items"][0]
    assert item["cost_amount"] is None and item["missing_amount_orders"] == 1
