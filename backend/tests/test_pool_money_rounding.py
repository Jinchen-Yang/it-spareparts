"""D-0082：互通池和价格纪律保留各自计算顺序，金额按分四舍五入。"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.etl import loader
from app.models.dimensions import DimPart
from app.models.system import SysImportBatch
from app.services import pool, pool_catalog, pool_metrics, pool_price_analysis, price_discipline, profit
from tests import factories as f


@pytest.mark.parametrize("amount,qty,expected", [
    ("2.01", "2", 1.01),
    ("0.5025", "0.5", 1.01),  # 先把总额取分会误算成 1.00
    ("0", "2", 0.0),
    ("2.01", "0", None),
    (None, "1", None),
])
def test_pool_average_uses_full_precision_before_rounding(amount, qty, expected):
    row = SimpleNamespace(
        amount=Decimal(amount) if amount is not None else None, qty=Decimal(qty),
        median=None, minimum=None, maximum=None, latest=None, latest_date=None,
        orders=1, lines=1,
    )
    metrics = pool_metrics._metrics_row(row.amount, row.qty, row.orders, row.latest_date)
    assert metrics["weighted_avg_unit_price"] == expected
    assert pool_price_analysis._stats(row)["weighted_avg"] == expected
    assert pool_price_analysis._price_map_stats(row)["weighted_avg"] == expected


def test_pool_delta_rounds_signed_midpoints_without_changing_comparison():
    ref = pool_metrics.price_reference("purchase", 2.005, True, 2.01, 2.00, False)
    assert ref["pool_avg_delta"] == -0.01
    assert ref["manual_limit_delta"] == 0.01
    assert ref["reference_status"] == "above_manual_max"
    assert ref["manual_limit_delta_pct"] == 0.0025


def test_savings_round_per_member_but_price_discipline_sums_raw_gaps(db):
    today = date(2026, 6, 1)
    parts = [DimPart(pn_std=pn) for pn in ("BASE", "COST-A", "COST-B")]
    batch = SysImportBatch(filename="prices.xlsx", file_type="purchase", file_hash="pool-round")
    db.add_all([*parts, batch])
    db.flush()
    gid = pool_catalog.create_pool(
        db, name="半分池", member_part_ids=[p.id for p in parts], operated_by="seed",
    )["group_id"]
    pool_catalog.set_price_policy(
        db, group_id=gid, version=1, purchase_value=Decimal("1.00"), operated_by="seed",
    )
    heads = {key: f.purchase_head(key, is_tax_inclusive=False) for key in ("P1", "P2")}
    loader.load(db, f.purchase_result(heads, [
        f.purchase_line("P1", "PL1", "BASE", price="1"),
        f.purchase_line("P2", "PL2", "BASE", price="1"),
        f.purchase_line("P1", "PL3", "COST-A", qty="0.5", price="3.01"),
        f.purchase_line("P1", "PL4", "COST-B", qty="0.5", price="3.01"),
    ]), batch.id, today)
    loader.load(db, f.sales_result({"S1": f.sales_head("S1")}, [
        f.sales_line("S1", "SL1", "COST-A", qty="0.5"),
        f.sales_line("S1", "SL2", "COST-B", qty="0.5"),
    ]), batch.id, today)
    db.commit()
    profit.recompute(db)

    # 每个成员 (3.01 - 1.00) × 0.5 = 1.005。清单与详情均累加取分后的节省额。
    savings = pool.analyze(db, gid, as_of=today)["savings"]
    assert [row["theoretical_saving"] for row in savings["opportunities"]] == [1.01, 1.01]
    assert savings["theoretical_max"] == savings["supply_available_upper"] == 2.02
    item = pool.list_pools(db, as_of=today, sort="savings")["items"][0]
    assert item["theoretical_saving"] == item["supply_available_upper"] == 2.02

    # 价格纪律在 SQL 中汇总未舍入的差额，再分别为汇总和明细取分。
    summary = price_discipline.summary(db, as_of=today, date_from=date(2026, 1, 1), date_to=today)
    assert summary["purchase"]["total_gap"] == 2.01
    assert [row["total_gap"] for row in summary["recent_violations"]] == [1.01, 1.01]
