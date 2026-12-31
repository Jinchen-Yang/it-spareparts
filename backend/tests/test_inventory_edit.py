"""分仓期初修正以管理员实际打开的快照为准。"""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.dimensions import DimPart
from app.models.inventory import Inventory
from app.models.system import SysAuditLog
from tests.boss_board_helpers import client_for


@pytest.fixture()
def stock(db):
    part = DimPart(pn_std="INV-EDIT")
    db.add(part)
    db.flush()
    db.add(Inventory(
        raw_inventory_id="EDIT-1", part_id=part.id, pn_std=part.pn_std, warehouse="合成仓",
        source_qty=Decimal("7"), manual_qty=Decimal("2"), is_qty_overridden=True,
        snapshot_date=date(2026, 12, 30), unit_cost=Decimal("1.25"), inventory_value=Decimal("2.50"),
    ))
    db.commit()
    return client_for(db, username="inventory-editor", role="admin")


def warehouse(client):
    result = client.get("/api/inventory/dynamic")
    assert result.status_code == 200
    return result.json()["items"][0]["warehouses"][0]


def test_stale_save_and_undo_cannot_overwrite_a_new_correction(db, stock):
    before = warehouse(stock)
    path = f"/api/inventory/{before['id']}"
    # 第一位管理员使用原版客户端，第二位仍持有打开弹窗时的期初。
    assert stock.put(path, json={"manual_qty": 4, "reason": "实盘"}).status_code == 200
    for change in ({"manual_qty": 2, "safety_stock": 1}, {"clear_override": True}):
        result = stock.put(path, json={**change, "expected_revision": before["edit_revision"]})
        assert result.status_code == 409
    after = warehouse(stock)
    assert after["manual_qty"] == 4 and after["inventory_value"] == 5
    assert after["safety_stock"] is None
    assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.entity_type == "inventory")) == 1


def test_simultaneous_edits_from_the_same_snapshot_only_write_once(db, stock):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    second = client_for(db, username="second-editor", role="admin")
    before = warehouse(stock)
    both_ready = Barrier(2, timeout=10)

    def save(client, quantity):
        both_ready.wait()
        return client.put(f"/api/inventory/{before['id']}", json={
            "manual_qty": quantity, "expected_revision": before["edit_revision"], "reason": "盘点",
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(save, stock, 4)
        other = pool.submit(save, second, 5)
        responses = [first.result(), other.result()]
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert warehouse(stock)["manual_qty"] == winner["manual_qty"]
    assert db.scalar(select(func.count()).select_from(SysAuditLog).where(
        SysAuditLog.entity_type == "inventory")) == 1


def test_zero_safety_and_reimport_invalidate_undo_but_cost_recalculation_does_not(db, stock):
    before = warehouse(stock)
    path = f"/api/inventory/{before['id']}"
    inv = db.get(Inventory, before["id"])
    inv.inventory_value = Decimal("2.51")
    db.commit()
    updated = stock.put(path, json={"safety_stock": 0, "expected_revision": before["edit_revision"]})
    assert updated.status_code == 200
    assert updated.json()["inventory_value"] == 2.51
    current = warehouse(stock)
    assert current["safety_stock"] == 0
    assert current["edit_revision"] != before["edit_revision"]
    inv.snapshot_date = date(2026, 12, 31)
    db.commit()
    assert stock.put(path, json={
        "clear_override": True, "expected_revision": current["edit_revision"],
    }).status_code == 409
    latest = warehouse(stock)
    assert latest["manual_qty"] == 2
    assert stock.put(path, json={
        "clear_override": True, "expected_revision": latest["edit_revision"],
    }).status_code == 200
    assert warehouse(stock)["qty"] == 7
