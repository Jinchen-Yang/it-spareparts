"""库存成本回填与正式采购税口径保持同一规则。"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.etl import loader
from app.models.inventory import Inventory
from app.models.system import SysImportBatch
from app.services import inventory
from tests import factories as f


def test_backfill_costs_only_explicit_true_is_tax_inclusive(db):
    purchase_batch = SysImportBatch(
        filename="inventory-cost-purchase.xlsx",
        file_type="purchase",
        file_hash="inventory-cost-purchase",
    )
    inventory_batch = SysImportBatch(
        filename="inventory-cost-stock.xlsx",
        file_type="inventory",
        file_hash="inventory-cost-stock",
    )
    db.add_all([purchase_batch, inventory_batch])
    db.flush()

    loader.load(
        db,
        f.purchase_result(
            {
                "P-TRUE": f.purchase_head(
                    "P-TRUE",
                    is_tax_inclusive=True,
                    tax_rate=Decimal("0.06"),
                ),
                "P-FALSE": f.purchase_head(
                    "P-FALSE",
                    is_tax_inclusive=False,
                    tax_rate=Decimal("0.06"),
                ),
                "P-NONE": f.purchase_head(
                    "P-NONE",
                    is_tax_inclusive=None,
                    tax_rate=Decimal("0.99"),
                ),
            },
            [
                f.purchase_line("P-TRUE", "PL-TRUE", "PN-COST-TRUE", price="113"),
                f.purchase_line("P-FALSE", "PL-FALSE", "PN-COST-FALSE", price="113"),
                f.purchase_line("P-NONE", "PL-NONE", "PN-COST-NONE", price="113"),
            ],
        ),
        purchase_batch.id,
        date(2026, 7, 29),
    )
    loader.load(
        db,
        f.inventory_result(
            [
                f.inventory_row("INV-TRUE", "PN-COST-TRUE", qty="2"),
                f.inventory_row("INV-FALSE", "PN-COST-FALSE", qty="2"),
                f.inventory_row("INV-NONE", "PN-COST-NONE", qty="2"),
            ]
        ),
        inventory_batch.id,
        date(2026, 7, 29),
    )
    db.commit()

    inventory.backfill_costs(db)

    rows = {
        row.pn_std: row
        for row in db.scalars(
            select(Inventory).where(
                Inventory.pn_std.in_(
                    ["PN-COST-TRUE", "PN-COST-FALSE", "PN-COST-NONE"]
                )
            )
        )
    }
    assert rows["PN-COST-TRUE"].unit_cost == Decimal("100.00")
    assert rows["PN-COST-TRUE"].inventory_value == Decimal("200.00")
    assert rows["PN-COST-FALSE"].unit_cost == Decimal("113.00")
    assert rows["PN-COST-FALSE"].inventory_value == Decimal("226.00")
    assert rows["PN-COST-NONE"].unit_cost == Decimal("113.00")
    assert rows["PN-COST-NONE"].inventory_value == Decimal("226.00")


def test_manual_save_reprices_only_when_effective_quantity_changes(db):
    """D-0082：回填用完整均价 2.005，人工改量才使用已存单价 2.01。"""
    purchase = SysImportBatch(filename="purchase.xlsx", file_type="purchase", file_hash="cost")
    stock = SysImportBatch(filename="inventory.xlsx", file_type="inventory", file_hash="stock")
    db.add_all([purchase, stock])
    db.flush()
    loader.load(
        db,
        f.purchase_result(
            {"P1": f.purchase_head("P1", is_tax_inclusive=False)},
            [
                f.purchase_line("P1", "PL1", "PN-MID", price="2.00"),
                f.purchase_line("P1", "PL2", "PN-MID", price="2.01"),
            ],
        ),
        purchase.id,
        date(2026, 7, 29),
    )
    loader.load(
        db,
        f.inventory_result([f.inventory_row("INV-MID", "PN-MID", qty="2")]),
        stock.id,
        date(2026, 7, 29),
    )
    db.commit()
    inventory.backfill_costs(db)
    row = db.scalar(select(Inventory).where(Inventory.pn_std == "PN-MID"))
    assert row.unit_cost == Decimal("2.01")
    assert row.inventory_value == Decimal("4.01")

    def save(*, qty=None, safety=None, clear=False):
        after = inventory.update_inventory(db, row.id, qty, safety, clear, "盘点", "tester")
        db.refresh(row)
        assert after["inventory_value"] == float(row.inventory_value)
        return row.inventory_value

    assert save(safety=Decimal("1")) == Decimal("4.01")
    assert row.safety_stock == Decimal("1")
    assert save(qty=Decimal("2")) == Decimal("4.01")
    assert row.is_qty_overridden
    assert save(qty=Decimal("2.0004")) == Decimal("4.01")
    assert row.manual_qty == Decimal("2")
    assert save(clear=True) == Decimal("4.01")
    assert not row.is_qty_overridden
    assert save(qty=Decimal("0.5")) == Decimal("1.01")
    assert save(qty=Decimal("-0.5")) == Decimal("-1.01")
    assert save(clear=True) == Decimal("4.02")
