"""D-0089 合格来源允许超参考量和零余量，旧循环只扣实际占用。"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.test_inspection_repair_orders import (
    BASE,
    _candidate_response,
    _command,
    _create_payload,
    _legacy_order,
    _old_result,
    _user,
)
from tests.test_maintenance_analytics import _part, _project
from tests.test_maintenance_return_metrics import _receipt


def test_over_reference_edit_then_reuse_a_fully_consumed_receipt(db):
    project = _project(db, "REF-PROJECT")
    part = _part(db, "REF-QTY")
    receipt = _receipt(db, project, part, "2")
    db.commit()
    with (
        _user(db, "ref-supervisor", "page_repair_order_supervisor", role="admin") as supervisor,
        _user(db, "ref-tech", "page_repair_order_technician"),
        _user(db, "ref-legacy", "page_cycle_repair") as legacy,
    ):
        def available():
            result = _candidate_response(supervisor, part.pn_std)
            assert result["total"] == 1
            assert result["items"][0]["receiptId"] == receipt.rkd_line_id
            return result["items"][0]["availableQty"]

        assert available() == 2
        payload = _create_payload(receipt, 5, "ref-tech")
        created = _command(supervisor, "/orders", "supervisor", payload)
        assert created.status_code == 201, created.text
        order = created.json()
        assert order["lines"][0]["qty"] == 5
        assert available() == 2
        assert _old_result(legacy, part.id, 2).status_code == 201
        assert available() == 0
        changed = _command(supervisor, f"/orders/{order['id']}/actions", "supervisor", {
            "type": "edit", "version": order["version"], "mode": "external",
            "assignee": "ref-tech", "lines": [{
                "pn": part.pn_std, "qty": 8, "fixed": 0, "unfixed": 0,
                "sourceReceiptId": receipt.rkd_line_id, "sourceVersion": receipt.version,
            }],
        })
        assert changed.status_code == 200, changed.text
        assert changed.json()["lines"][0]["qty"] == 8
        another = _command(supervisor, "/orders", "supervisor", payload)
        assert another.status_code == 201, another.text
        assert another.json()["id"] != order["id"]
        assert available() == 0
        assert _old_result(legacy, part.id, 1).status_code == 400
        assert db.scalar(
            text("SELECT pending_qty FROM v_repair_pool WHERE part_id = :part"),
            {"part": part.id},
        ) == 0


def test_legacy_reservation_only_shrinks_and_remains_part_of_fifo_capacity(db):
    project = _project(db, "REF-LEGACY")
    part = _part(db, "REF-OLD")
    receipt = _receipt(db, project, part, "5")
    db.commit()
    with (
        _user(db, "old-supervisor", "page_repair_order_supervisor", role="admin") as supervisor,
        _user(db, "old-tech", "page_repair_order_technician"),
        _user(db, "old-fifo-a", "page_cycle_repair") as fifo_a,
        _user(db, "old-fifo-b", "page_cycle_repair") as fifo_b,
    ):
        order = _legacy_order(
            db, "old-supervisor", part.pn_std, 3, technician="old-tech", receipt=receipt,
        )
        assert _candidate_response(supervisor, part.pn_std)["items"][0]["availableQty"] == 2
        for qty, reserved in ((8, 3), (2, 2), (8, 2)):
            saved = _command(supervisor, f"/orders/{order['id']}/actions", "supervisor", {
                "type": "edit", "version": order["version"], "mode": "external",
                "assignee": "old-tech", "lines": [{
                    "pn": part.pn_std, "qty": qty, "fixed": 0, "unfixed": 0,
                    "sourceReceiptId": receipt.rkd_line_id, "sourceVersion": receipt.version,
                }],
            })
            assert saved.status_code == 200, saved.text
            order = saved.json()
            assert order["lines"][0]["qty"] == qty
            assert db.scalar(
                text("SELECT order_qty FROM v_repair_receipt_deductions WHERE receipt_id = :receipt"),
                {"receipt": receipt.rkd_line_id},
            ) == reserved
            assert _candidate_response(supervisor, part.pn_std)["items"][0]["availableQty"] == 5 - reserved

        # 两笔实扣仍只能有一笔成功。原单占用与实扣共同保护返还行。
        part_id = part.id
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_old_result, client, part_id, 3) for client in (fifo_a, fifo_b)]
            assert sorted(future.result().status_code for future in futures) == [201, 400]
        assert _candidate_response(supervisor, part.pn_std)["items"][0]["availableQty"] == 0
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE maintenance_rkd_return_line SET qty=4 WHERE rkd_line_id=:receipt"),
                {"receipt": receipt.rkd_line_id},
            )
            db.commit()
        db.rollback()
        assert receipt.qty == 5


def test_receipt_rebound_to_another_part_cannot_silently_extend_the_original_task(db):
    project = _project(db, "REBIND-PROJECT")
    original, new_part = _part(db, "REFERENCE-A"), _part(db, "REFERENCE-B")
    receipt = _receipt(db, project, original, "2")
    db.commit()
    with (
        _user(db, "rebind-supervisor", "page_repair_order_supervisor", role="admin") as supervisor,
        _user(db, "rebind-tech", "page_repair_order_technician"),
    ):
        created = _command(supervisor, "/orders", "supervisor", _create_payload(receipt, 1, "rebind-tech"))
        assert created.status_code == 201, created.text
        order = created.json()
        receipt.part_id, receipt.pn, receipt.version = new_part.id, new_part.pn_std, receipt.version + 1
        db.commit()
        assert _candidate_response(supervisor, new_part.pn_std)["items"][0]["availableQty"] == 2
        response = _command(supervisor, f"/orders/{order['id']}/actions", "supervisor", {
            "type": "edit", "version": order["version"], "mode": "external",
            "assignee": "rebind-tech", "lines": [{
                "pn": original.pn_std, "qty": 4, "fixed": 0, "unfixed": 0,
                "sourceReceiptId": receipt.rkd_line_id, "sourceVersion": receipt.version,
            }],
        })
        assert response.status_code == 409, response.text
        current = supervisor.get(f"{BASE}/orders", params={"role": "supervisor"}).json()[0]
        assert current["version"] == order["version"]
        assert current["lines"][0]["pn"] == original.pn_std and current["lines"][0]["qty"] == 1


def test_split_reference_cannot_offset_a_stale_increase_with_a_decrease(db):
    project = _project(db, "SPLIT-PROJECT")
    part = _part(db, "REFERENCE-SPLIT")
    receipt = _receipt(db, project, part, "1")
    db.commit()
    with (
        _user(db, "split-supervisor", "page_repair_order_supervisor", role="admin") as supervisor,
        _user(db, "split-tech", "page_repair_order_technician"),
    ):
        data = _create_payload(receipt, 3, "split-tech")
        data["lines"].append(dict(data["lines"][0]))
        created = _command(supervisor, "/orders", "supervisor", data)
        assert created.status_code == 201, created.text
        order = created.json()
        stale = receipt.version
        receipt.version += 1
        db.commit()

        def change(version):
            return _command(supervisor, f"/orders/{order['id']}/actions", "supervisor", {
                "type": "edit", "version": order["version"], "mode": "external",
                "assignee": "split-tech", "sourceIndices": [0, 1], "lines": [{
                    "pn": part.pn_std, "qty": qty, "fixed": 0, "unfixed": 0,
                    "sourceReceiptId": receipt.rkd_line_id, "sourceVersion": version,
                } for qty in (5, 1)],
            })

        assert change(stale).status_code == 409
        saved = change(receipt.version)
        assert saved.status_code == 200, saved.text
        assert [line["qty"] for line in saved.json()["lines"]] == [5, 1]
        assert _candidate_response(supervisor, part.pn_std)["items"][0]["availableQty"] == 1
