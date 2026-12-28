"""Run only against a disposable InvenTree PostgreSQL database (tests/run.sh)."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.conf import settings
from django.db import connection, connections
from django.test import Client
from part.models import Part
from stock.models import StockItem
from stock.status_codes import StockStatus

from shop_stock.models import SKU, Movement, Receipt

assert connection.vendor == "postgresql"
assert connection.settings_dict["NAME"] == "warehouse"
assert os.environ["INVENTREE_COMMIT_HASH"] == "0a803ef"


def request(path, body, code=200):
    client = Client(HTTP_HOST="localhost")
    response = client.post(
        "/v1/" + path,
        body,
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer " + settings.SHOP_STOCK_TOKEN,
    )
    data = response.json()
    assert response.status_code == code, (path, body, response.status_code, data)
    return data


def uid():
    return str(uuid4())


def binding(tracked=False):
    return dict(
        request_id=uid(),
        actor="仓管",
        pn_id=uid(),
        pn="TEST-PN-" + uid(),
        good_sku_id=uid(),
        bad_sku_id=uid(),
        tracked=tracked,
    )


def cmd(sku, action, qty, version, location="A", **kwargs):
    return dict(
        request_id=uid(),
        actor="仓管",
        sku_id=sku,
        action=action,
        quantity=qty,
        expected_version=version,
        location=location,
        notes="验证",
        **kwargs,
    )


def balance(sku):
    return request("balances", dict(sku_ids=[sku]))["balances"][0]


def send(body, status=200):
    return request("command", body, status)


def check_balance(sku, qty, available, reserved, version):
    data = balance(sku)
    assert (data["on_hand"], data["available"], data["reserved"], data["version"]) == (
        qty,
        available,
        reserved,
        version,
    ), data


def physical():
    body = binding()
    good, bad = body["good_sku_id"], body["bad_sku_id"]
    assert request("balances", {"sku_ids": [good]}) == {"balances": []}
    initial = request("bind", body)
    assert initial == request("bind", body)
    check_balance(good, 0, 0, 0, 0)
    assert request("bind", {**body, "tracked": True, "request_id": uid()}, 409)
    request("bind", {**body, "request_id": uid(), "pn_id": uid()}, 409)
    receive = cmd(good, "receive", 10, 0)
    send(receive)
    assert send(receive)["replayed"]
    assert send({**receive, "quantity": 9}, 409)["code"] == "request_conflict"
    for qty in (True, -1, 0, 1.2, "3", 399961):
        send(cmd(good, "receive", qty, 1), 422)
    send(cmd(good, "receive", 1, 1, serials=["201"]), 422)
    send(cmd(good, "count", 3, 0), 409)
    send(cmd(good, "count", 9, 1))
    assert send(cmd(good, "issue", 10, 2), 409)["code"] == "insufficient_stock"
    check_balance(good, 9, 9, 0, 2)
    send(cmd(good, "transfer", 3, 2, destination="HOLD"))
    check_balance(good, 9, 6, 0, 3)
    send(cmd(good, "transfer", 1, 3, "HOLD", destination="B"))
    check_balance(good, 9, 7, 0, 4)
    send(cmd(good, "regrade", 4, 4))
    check_balance(good, 5, 3, 0, 5)
    check_balance(bad, 4, 4, 0, 1)
    assert send(receive)["balances"][0]["on_hand"] == 5
    send(cmd(bad, "issue", 4, 1))
    check_balance(bad, 0, 0, 0, 2)
    assert SKU.objects.get(id=bad).part.stock_items.count() == 0
    assert Part.objects.get(pk=SKU.objects.get(id=bad).product.template_id).virtual
    hist = request("history", dict(sku_id=bad, limit=2))["items"]
    assert [item["action"] for item in hist] == ["issue", "regrade"]
    assert hist[1]["from_sku_id"] == good
    print("PASS quantity, replay, count, transfer, quarantine, change grade, deplete, history")


physical()


def reserve_flow():
    body = binding()
    good = body["good_sku_id"]
    request("bind", body)
    send(cmd(good, "receive", 2, 0))
    send(cmd(good, "receive", 3, 1, "B"))
    send(cmd(good, "receive", 4, 2, "HOLD"))
    order = uid()
    send(cmd(good, "reserve", 6, 3, "", reservation_id=order), 409)
    reserve = cmd(good, "reserve", 4, 3, "", reservation_id=order)
    send(reserve)
    check_balance(good, 9, 1, 4, 4)
    send(cmd(good, "issue", 1, 4), 409)
    send(cmd(good, "count", 1, 4), 409)
    send(cmd(good, "transfer", 1, 4, destination="C"), 409)
    send(cmd(good, "regrade", 1, 4), 409)
    send(cmd(good, "release", 3, 4, "", reservation_id=order), 409)
    send(cmd(good, "reserve", 1, 4, "", reservation_id=order), 409)
    send(cmd(good, "issue", 1, 4, "HOLD"), 422)
    send(cmd(good, "ship", 4, 4, "", reservation_id=order))
    check_balance(good, 5, 1, 0, 5)
    assert send(reserve)["replayed"]
    send(cmd(good, "release", 4, 5, "", reservation_id=order), 409)
    order2 = uid()
    send(cmd(good, "reserve", 1, 5, "", reservation_id=order2))
    send(cmd(good, "release", 1, 6, "", reservation_id=order2))
    check_balance(good, 5, 1, 0, 7)
    send(cmd(good, "count", 0, 7, "B"))
    check_balance(good, 4, 0, 0, 8)
    print("PASS multi-location reserve, release, ship, duplicate order, protections")


def serial_flow():
    body = binding(tracked=True)
    good, bad = body["good_sku_id"], body["bad_sku_id"]
    body["opening"] = [
        dict(sku_id=bad, location="B", quantity=1, serials=["101"]),
        dict(sku_id=good, location="A", quantity=2, serials=["101", "102"]),
    ]
    before = Part.objects.count()
    assert request("bind", body, 422)["code"] == "duplicate_serial"
    assert Part.objects.count() == before
    assert not SKU.objects.filter(pk__in=[good, bad]).exists()
    assert not Receipt.objects.filter(pk=body["request_id"]).exists()
    body["opening"][0]["serials"] = ["103"]
    lookup = dict(pn_id=body["pn_id"], request_id=body["request_id"])
    assert request("binding", lookup) == {"balances": []}
    first = request("bind", body)
    assert first == request("bind", body)
    assert first == request("binding", lookup)
    wrong = {**lookup, "request_id": uid()}
    assert request("binding", wrong, 409)["code"] == "binding_conflict"
    assert not Receipt.objects.filter(pk=wrong["request_id"]).exists()
    request("bind", {**body, "request_id": uid()}, 409)
    check_balance(good, 2, 2, 0, 1)
    check_balance(bad, 1, 1, 0, 1)
    send(cmd(good, "receive", 2, 1), 422)
    send(cmd(good, "receive", 2, 1, serials=["101", " 101 "]), 422)
    send(cmd(good, "receive", 1, 1, serials=["103"]), 409)
    send(cmd(good, "transfer", 1, 1, destination="B"), 422)
    send(cmd(good, "issue", 1, 1), 422)
    send(cmd(good, "regrade", 1, 1), 422)
    send(cmd(good, "count", 0, 1), 409)
    send(cmd(good, "count", 2, 1, serials=["101", "102"]))
    item = StockItem.objects.get(part=SKU.objects.get(id=good).part, serial="102")
    send(cmd(good, "regrade", 1, 2, serials=["102"]))
    check_balance(good, 1, 1, 0, 3)
    check_balance(bad, 2, 2, 0, 2)
    item.refresh_from_db()
    assert item.part_id == SKU.objects.get(id=bad).part_id and item.serial == "102"
    order = uid()
    send(cmd(good, "reserve", 1, 3, "", reservation_id=order))
    send(cmd(good, "regrade", 1, 4, serials=["101"]), 409)
    send(cmd(good, "ship", 1, 4, "", reservation_id=order))
    check_balance(good, 0, 0, 0, 5)
    send(cmd(good, "receive", 1, 5, serials=["101"]), 409)
    send(cmd(good, "receive", 1, 5, "HOLD", serials=["101"]))
    check_balance(good, 1, 0, 0, 6)
    send(cmd(good, "transfer", 1, 6, "HOLD", destination="F", serials=["101"]))
    check_balance(good, 1, 1, 0, 7)
    history = request("history", dict(sku_id=good))["items"]
    assert [h["serials"] for h in history if h.get("reservation_id") == order] == [["101"], ["101"]]
    assert (
        StockItem.objects.get(
            serial="101",
            part=SKU.objects.get(id=good).part,
        ).status
        == StockStatus.OK.value
    )
    print("PASS atomic opening rollback, SN, duplicate across grades, dispatch and return")


def concurrent():
    body = binding()
    sku = body["good_sku_id"]
    request("bind", body)

    def race(left, right):
        ready = Barrier(2)

        def attempt(command):
            try:
                ready.wait(timeout=10)
                response = Client(HTTP_HOST="localhost").post(
                    "/v1/command",
                    command,
                    content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer " + settings.SHOP_STOCK_TOKEN,
                )
                return response.status_code, response.json()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(attempt, [left, right]))

    opening = cmd(sku, "receive", 1, 0)
    result = race(opening, opening)
    assert sorted(item["replayed"] for code, item in result if code == 200) == [False, True]
    check_balance(sku, 1, 1, 0, 1)
    orders = [cmd(sku, "reserve", 1, 1, "", reservation_id=uid()) for _ in range(2)]
    result = race(*orders)
    assert sorted(code for code, _ in result) == [200, 409], result
    assert [item["code"] for code, item in result if code == 409] == ["stale_version"]
    check_balance(sku, 1, 0, 1, 2)
    assert Movement.objects.filter(sku_id=sku).count() == 2
    print("PASS concurrent replay and two orders competing for one unit")


def policy():
    client = Client(HTTP_HOST="localhost")
    for endpoint in ("bind", "binding", "command", "history", "balances"):
        assert (
            client.post("/v1/" + endpoint, {}, content_type="application/json").status_code == 403
        )
    assert client.get("/api/stock/").status_code == 404
    assert client.get("/healthz").status_code == 200
    request("balances", {"sku_ids": [uid()] * 201}, 422)
    request("history", {"sku_id": uid(), "limit": 51}, 422)
    print("PASS token auth, no upstream stock routes, limits")


reserve_flow()
serial_flow()
concurrent()
policy()


def opening_replay():
    body = binding()
    g, b = body["good_sku_id"], body["bad_sku_id"]
    body["opening"] = [
        dict(sku_id=g, location=" A ", quantity=10, serials=[]),
        dict(sku_id=b, location="hold", quantity=3, serials=[]),
    ]
    lookup = dict(pn_id=body["pn_id"], request_id=body["request_id"])
    assert request("binding", lookup) == {"balances": []}
    first = request("bind", body)
    assert first == request("bind", body)
    assert first == request("binding", lookup)
    wrong = {**lookup, "request_id": uid()}
    assert request("binding", wrong, 409)["code"] == "binding_conflict"
    assert not Receipt.objects.filter(pk=wrong["request_id"]).exists()
    check_balance(g, 10, 10, 0, 1)
    check_balance(b, 3, 0, 0, 1)
    for sku_id, qty, code in ((g, 10, "A"), (b, 3, "HOLD")):
        items = request("history", dict(sku_id=sku_id, limit=50))["items"]
        assert len(items) == 1
        item = items[0]
        assert item["request_id"] == body["request_id"]
        assert item["sku_id"] == sku_id
        assert item["quantity"] == qty and item["location"] == code
        assert item["serials"] == [] and item["actor"] == body["actor"]
    send(cmd(g, "receive", 399960, 1))
    current = request("bind", body)
    assert current == request("balances", {"sku_ids": [g, b]})
    assert current == request("binding", lookup)
    check_balance(g, 399970, 399970, 0, 2)
    send(cmd(g, "receive", 399961, 2), 422)
    send(cmd(g, "transfer", 5, 2, destination="HOLD"))
    send(cmd(g, "transfer", 1, 3, "HOLD", destination="A"))
    check_balance(g, 399970, 399966, 0, 4)
    send(cmd(g, "count", 23, 4))
    check_balance(g, 27, 23, 0, 5)
    print("PASS two-grade opening, binding lookup, history, location count and aggregate")


opening_replay()


def partial_allocation():
    body = binding()
    good, bad = body["good_sku_id"], body["bad_sku_id"]
    request("bind", body)
    send(cmd(good, "receive", 10, 0))
    order = uid()
    send(cmd(good, "reserve", 5, 1, "", reservation_id=order))
    send(cmd(good, "transfer", 2, 2, destination="HOLD"))
    send(cmd(good, "regrade", 3, 3))
    check_balance(good, 7, 0, 5, 4)
    check_balance(bad, 3, 3, 0, 1)
    send(cmd(good, "ship", 5, 4, "", reservation_id=order))
    check_balance(good, 2, 0, 0, 5)
    # Simulate a forbidden external writer changing a bin's expected stock status.
    StockItem.objects.filter(part=SKU.objects.get(id=good).part).update(status=StockStatus.OK.value)
    response = request("balances", {"sku_ids": [good]}, 409)
    assert response["code"] == "inventory_inconsistent"
    print("PASS partial allocation and conflicting HOLD status")


partial_allocation()
