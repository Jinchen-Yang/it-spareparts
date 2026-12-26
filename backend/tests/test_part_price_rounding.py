"""D-0082：价格汇总只在最终结果取分，避免平均价受进程默认舍入方式影响。"""
from datetime import date, timedelta
from decimal import ROUND_DOWN, localcontext

from app import business_time
from app.etl import loader
from app.models.system import SysImportBatch
from app.services import part_overview, profit, purchase_analysis
from tests import factories as f


def test_purchase_pn_and_weighted_sales_references_round_after_averaging(db, monkeypatch):
    today = date(2026, 11, 10)
    monkeypatch.setattr(business_time, "business_today", lambda: today)
    pn = "PN-HALF-CENT"
    purchases, sales, purchase_lines, sales_lines = {}, {}, [], []
    # 最新至最旧的权重为 4、3、2、1。普通均价和按排名加权均价均为 1.005。
    for i, price in enumerate(["1.01", "1.00", "1.00", "1.01"]):
        on = today - timedelta(days=i)
        purchases[f"P{i}"] = f.purchase_head(f"P{i}", on=on, is_tax_inclusive=False)
        purchase_lines.append(f.purchase_line(f"P{i}", f"PL{i}", pn, price=price))
        sales[f"S{i}"] = f.sales_head(f"S{i}", on=on)
        sales_lines.append(f.sales_line(f"S{i}", f"SL{i}", pn, price=price))
    for result in (f.purchase_result(purchases, purchase_lines), f.sales_result(sales, sales_lines)):
        batch = SysImportBatch(filename="prices.xlsx", file_type=result.file_type,
                               file_hash=f"half-cent-{result.file_type}")
        db.add(batch)
        db.flush()
        loader.load(db, result, batch.id, today)
    db.commit()
    profit.recompute(db)
    db.commit()

    with localcontext() as ctx:
        ctx.rounding = ROUND_DOWN
        quick = part_overview.quick_pricing(db, pn)
        overview = part_overview.get_overview(db, pn)
        analysis = purchase_analysis.analysis(db, days=7)
    assert quick["recent_purchase_avg"] == quick["avg_sale_price_90d"] == 1.01
    assert quick["ref_sale_samples"] == 4
    assert quick["ref_sale_price"] == overview["sale_price_ref"]["ref_sale_price"] == 1.01
    assert overview["profit_summary"]["avg_purchase_cost"] == 1.01
    assert overview["profit_summary"]["avg_sale_price"] == 1.01
    assert analysis["rows"][0]["channels"][0]["amount"] == 4.02
