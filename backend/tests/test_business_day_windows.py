"""D-0081：同一批边界单在明细、分析、单品定价和动态库存中按上海日筛选。"""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app import business_time
from app.etl import loader
from app.models.system import SysImportBatch
from app.services import part_overview, profit, purchase_analysis, purchase_query
from tests import factories as f


TODAY = date(2027, 1, 1)
PN = "WINDOW-PN"


def test_shanghai_year_boundary_and_inclusive_days():
    midnight = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
    assert business_time.business_today(midnight - timedelta(microseconds=1)) == date(2026, 12, 31)
    assert business_time.business_today(midnight) == TODAY
    assert business_time.recent_days(1, as_of=TODAY) == (TODAY, TODAY)
    assert business_time.recent_days(7, as_of=TODAY) == (date(2026, 12, 26), TODAY)
    with pytest.raises(ValueError):
        business_time.recent_days(0)


def _load(db, result, snapshot=TODAY):
    kind = result.file_type
    batch = SysImportBatch(filename=f"{kind}.xlsx", file_type=kind, file_hash=f"window-{kind}")
    db.add(batch)
    db.flush()
    loader.load(db, result, batch.id, snapshot)
    db.commit()


def test_recent_analysis_drilldown_and_cancellations_share_window(db, monkeypatch):
    monkeypatch.setattr(business_time, "business_today", lambda: TODAY)
    heads, lines = {}, []
    for days in (-1, 0, 6, 7, 29, 30):
        for status in ("已生效", "已取消"):
            key = f"P{days}-{status}"
            heads[key] = f.purchase_head(key, on=TODAY - timedelta(days=days), data_status=status)
            lines.append(f.purchase_line(key, f"L{key}", PN))
    _load(db, f.purchase_result(heads, lines))

    for days, offsets in [(1, [0]), (7, [0, 6]), (30, [0, 6, 7, 29])]:
        recent = purchase_query.recent_purchases(db, days=days)
        expected = [f"P{d}-已生效" for d in offsets]
        assert [r["order_no"] for r in recent["items"]] == expected
        assert purchase_query.recent_purchases(db, days=days, status="全部")["total"] == 2 * len(offsets)
        summary = purchase_analysis.cancellation_stats(db, days=days)["summary"]
        assert (summary["total"], summary["cancelled"]) == (2 * len(offsets), len(offsets))
        detail = purchase_analysis.part_purchases(db, part_id=recent["items"][0]["part_id"], days=days)
        assert [r["order_no"] for r in detail["items"]] == expected
    assert purchase_analysis.cancellation_stats(db)["summary"]["total"] == 12
    assert purchase_analysis.analysis(db)["window"]["since"] == "2026-12-26"
    assert purchase_analysis.analysis(db, as_of=date(2026, 12, 31))["window"]["until"] == "2026-12-31"


def test_pn_windows_cut_both_ends_before_weighting_and_keep_history(db, monkeypatch):
    purchases = {-1: 999, 0: 10, 14: 20, 15: 800}
    sales = {-1: 999, 0: 30, 29: 60, 30: 90, 89: 120, 90: 800}
    _load(db, f.purchase_result(
        {str(i): f.purchase_head(str(i), on=TODAY - timedelta(days=i)) for i in purchases},
        [f.purchase_line(str(i), f"PL{i}", PN, price=str(v)) for i, v in purchases.items()],
    ))
    _load(db, f.sales_result(
        {str(i): f.sales_head(str(i), on=TODAY - timedelta(days=i)) for i in sales},
        [f.sales_line(str(i), f"SL{i}", PN, price=str(v)) for i, v in sales.items()],
    ))
    _load(db, f.inventory_result([f.inventory_row("anchor", PN, qty="5")]), TODAY - timedelta(days=14))
    profit.recompute(db)
    db.commit()

    clock = Mock(return_value=TODAY)
    monkeypatch.setattr(business_time, "business_today", clock)
    quick = part_overview.quick_pricing(db, PN)
    clock.assert_called_once_with()
    assert quick["recent_purchase_count"] == 2
    assert (quick["recent_purchase_min"], quick["recent_purchase_avg"], quick["recent_purchase_max"]) == (10, 15, 20)
    assert quick["avg_sale_price_90d"] == 75
    assert (quick["ref_sale_price"], quick["ref_sale_samples"]) == (40, 2)
    assert quick["last_purchase_date"] == TODAY + timedelta(days=1)
    assert quick["stock_total"] == 5

    clock.reset_mock()
    overview = part_overview.get_overview(db, PN)
    clock.assert_called_once_with()
    assert overview["sale_price_ref"]["ref_sale_price"] == 40
    assert overview["sales_velocity"]["qty_sold_90d"] == 4
    assert overview["sales_velocity"]["last_sale_date"] == TODAY + timedelta(days=1)
    stock = overview["stock_dynamic"]
    assert (stock["anchor_qty"], stock["in_qty"], stock["out_sales"]) == (5, 1, 1)
