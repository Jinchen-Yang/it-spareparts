"""D-0089 委内三级、委外两级的实名派工回归。"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.models.system import SysUser
from tests.test_inspection_repair_orders import BASE, _command, _legacy_order, _user


def _orders(client, role):
    response = client.get(f"{BASE}/orders", params={"role": role})
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()}


def _act(client, role, order, action, *, key=None, **params):
    return _command(client, f"/orders/{order['id']}/actions", role, {
        "type": action, "version": order["version"], **params,
    }, key)


def _ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _payload(mode="internal", **kwargs):
    return {"mode": mode, "lines": [{"pn": "DISPATCH-PN", "qty": 5}], **kwargs}


@pytest.mark.parametrize("mode", ["internal", "external"])
def test_new_orders_cannot_enter_legacy_pool(db, mode):
    with _user(db, "dispatch-sales", "page_repair_order_sales") as sales:
        response = _command(sales, "/orders", "sales", _payload(mode))
        assert response.status_code == 422, response.text
        assert _orders(sales, "sales") == {}


def test_internal_handoff_requires_matching_manager(db):
    with (
        _user(db, "dispatch-sales", "page_repair_order_sales") as sales,
        _user(db, "dispatch-manager", "page_repair_order_manager") as manager,
        _user(db, "dispatch-peer", "page_repair_order_manager") as peer,
        _user(db, "dispatch-tech", "page_repair_order_technician") as tech,
    ):
        create = _payload(manager="dispatch-manager")
        order = _ok(_command(sales, "/orders", "sales", create), 201)
        assert order["route"] == "managed" and order["stage"] == "awaiting_engineer"
        assert order["manager"] == order["managerName"] == "dispatch-manager"
        assert not order.get("assignee")
        assert order["id"] in _orders(manager, "manager")
        assert not _orders(peer, "manager")
        assert not _orders(tech, "technician")
        assert _act(peer, "manager", order, "assign", assignee="dispatch-tech").status_code == 404
        assert _act(tech, "technician", order, "claim").status_code == 404
        args = {"assignee": "dispatch-tech", "key": "dispatch-once"}
        active = _ok(_act(manager, "manager", order, "assign", **args))
        assert active["assignee"] == "dispatch-tech" and active["stage"] == "in_progress"
        replay = _act(manager, "manager", order, "assign", **args)
        assert replay.headers["Idempotency-Replayed"] == "true"
        assert _ok(replay)["version"] == active["version"]
        assert _orders(tech, "technician")[order["id"]]["version"] == order["version"] + 1


def test_session_candidates_respect_separate_roles_and_new_orders_reject_skipped_steps(db):
    with (
        _user(db, "session-supervisor", "page_repair_order_supervisor", role="admin") as supervisor,
        _user(db, "session-manager", "page_repair_order_manager") as manager,
        _user(db, "session-track", "page_repair_order_tracker") as tracker,
        _user(db, "session-tech", "page_repair_order_technician"),
    ):
        session = _ok(supervisor.get(f"{BASE}/session"))
        assert session["roles"] == ["supervisor"]
        assert [person["username"] for person in session["managers"]] == ["session-manager"]
        assert sorted(person["username"] for person in session["trackers"]) == ["session-tech", "session-track"]
        staff = _ok(manager.get(f"{BASE}/session"))["technicians"]
        assert [person["username"] for person in staff] == ["session-tech"]
        assert tracker.get(f"{BASE}/orders", params={"role": "technician"}).status_code == 403
        for body in [
            _payload(assignee="session-tech"),
            _payload(manager="session-tech"),
            _payload(manager="session-manager", assignee="session-tech"),
            _payload("external", manager="session-manager", assignee="session-track"),
            _payload("external", assignee="session-manager"),
        ]:
            assert _command(supervisor, "/orders", "supervisor", body).status_code == 422
        assert _orders(supervisor, "supervisor") == {}
        order = _ok(_command(supervisor, "/orders", "supervisor", _payload(manager="session-manager")), 201)
        assert _act(supervisor, "supervisor", order, "assign", assignee="session-tech").status_code == 403
        assert _act(manager, "manager", order, "assign", assignee="session-track").status_code == 422
        unchanged = {"mode": "internal", "lines": [{"pn": "DISPATCH-PN", "qty": 5, "fixed": 0, "unfixed": 0}]}
        for overrides in [
            {"assignee": "session-tech"},
            {"mode": "external", "assignee": "session-track"},
            {"lines": [{**unchanged["lines"][0], "fixed": 1}]},
        ]:
            response = _act(supervisor, "supervisor", order, "edit", **{**unchanged, **overrides})
            assert response.status_code in {403, 409, 422}, response.text
        assert _orders(manager, "manager")[order["id"]]["version"] == order["version"]


def test_concurrent_assignment_then_transfer_invalidates_the_former_team(db):
    with (
        _user(db, "race-sales", "page_repair_order_sales") as sales,
        _user(db, "race-manager", "page_repair_order_manager") as manager,
        _user(db, "race-peer", "page_repair_order_manager") as peer,
        _user(db, "race-a", "page_repair_order_technician") as first,
        _user(db, "race-b", "page_repair_order_technician") as second,
    ):
        order = _ok(_command(sales, "/orders", "sales", _payload(manager="race-manager")), 201)
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [
                pool.submit(_act, manager, "manager", order, "assign", assignee=name)
                for name in ("race-a", "race-b")
            ]
            responses = [write.result() for write in writes]
        assert sorted(response.status_code for response in responses) == [200, 409]
        active = next(response.json() for response in responses if response.status_code == 200)
        assert active["version"] == order["version"] + 1
        assert _orders(manager, "manager")[order["id"]]["assignee"] == active["assignee"]
        replacement = _ok(_act(sales, "sales", active, "dispatch", manager="race-peer"))
        assert replacement["stage"] == "awaiting_engineer" and not replacement.get("assignee")
        assert not _orders(first, "technician") and not _orders(second, "technician")
        assert not _orders(manager, "manager")
        assert _act(manager, "manager", replacement, "assign", assignee="race-a").status_code == 404
        reassigned = _ok(_act(peer, "manager", replacement, "assign", assignee="race-a"))
        assert reassigned["manager"] == "race-peer" and reassigned["assignee"] == "race-a"


def test_partial_return_reassign_repair_and_retry_keep_quantities_and_responsibility(db):
    with (
        _user(db, "partial-sales", "page_repair_order_sales") as sales,
        _user(db, "partial-manager", "page_repair_order_manager") as manager,
        _user(db, "partial-a", "page_repair_order_technician") as first,
        _user(db, "partial-b", "page_repair_order_technician") as second,
        _user(db, "partial-admin", "page_repair_order_disposition") as admin,
        _user(db, "partial-supervisor", "page_repair_order_supervisor") as supervisor,
    ):
        order = _ok(_command(sales, "/orders", "sales", _payload(manager="partial-manager")), 201)
        active = _ok(_act(manager, "manager", order, "assign", assignee="partial-a"))
        partial = _ok(_act(first, "technician", active, "result", line=0, fixed=2, unfixed=0))
        back = _ok(_act(first, "technician", partial, "return"))
        assert back["stage"] == "returned" and back["manager"] == "partial-manager"
        assert not back.get("assignee") and not _orders(first, "technician")
        again = _ok(_act(manager, "manager", back, "assign", assignee="partial-b"))
        assert again["lines"][0]["fixed"] == 2
        too_many = _act(second, "technician", again, "result", line=0, fixed=4, unfixed=0)
        assert too_many.status_code == 409
        done = _ok(_act(second, "technician", again, "result", line=0, fixed=1, unfixed=2))
        assert done["stage"] == "pending_disposition"
        assert _act(manager, "manager", done, "assign", assignee="partial-a").status_code == 409
        excessive = _act(admin, "admin", done, "dispose", line=0, result="fixed", kind="company", qty=4)
        assert excessive.status_code == 409
        sent = _ok(_act(admin, "admin", done, "dispose", line=0, result="fixed", kind="company", qty=3))
        args = {"line": 0, "result": "unfixed", "kind": "retry", "qty": 2, "key": "retry-once"}
        _ok(_act(admin, "admin", sent, "dispose", **args))
        assert _act(admin, "admin", sent, "dispose", **args).headers["Idempotency-Replayed"] == "true"
        orders = _orders(sales, "sales")
        assert len(orders) == 2
        closed = orders[order["id"]]
        assert closed["stage"] == "completed"
        assert {e["username"] for e in closed["history"]} >= {"partial-a", "partial-b", "partial-manager"}
        retry = orders[closed["lines"][0]["dispositions"][-1]["retryOrderId"]]
        assert retry["repairSource"] == {"orderId": order["id"], "line": 0}
        assert retry["stage"] == "awaiting_engineer" and retry["manager"] == "partial-manager"
        assert retry["route"] == "managed" and not retry.get("assignee")
        assert retry["lines"][0]["qty"] == 2 and retry["lines"][0]["pn"] == "DISPATCH-PN"
        assert _orders(manager, "manager")[retry["id"]]["stage"] == "awaiting_engineer"
        invalid = _act(supervisor, "supervisor", retry, "edit", mode="internal", lines=[
            {"pn": "DISPATCH-PN", "qty": 3, "fixed": 0, "unfixed": 0},
        ])
        assert invalid.status_code == 422


@pytest.mark.parametrize("deactivate", [False, True])
def test_external_direct_tracker_return_and_retry_have_a_recovery_path(db, deactivate):
    with (
        _user(db, "outside-sales", "page_repair_order_sales") as sales,
        _user(db, "outside-peer", "page_repair_order_sales") as peer,
        _user(db, "outside-tracker", "page_repair_order_tracker") as tracker,
        _user(db, "outside-replacement", "page_repair_order_tracker") as replacement,
        _user(db, "outside-admin", "page_repair_order_disposition") as admin,
    ):
        body = _payload("external", assignee="outside-tracker")
        order = _ok(_command(sales, "/orders", "sales", body), 201)
        assert order["route"] == "external" and order["stage"] == "in_progress"
        assert not order.get("manager") and order["assignee"] == "outside-tracker"
        assert not _orders(replacement, "tracker")
        back = _ok(_act(tracker, "tracker", order, "return"))
        assert back["stage"] == "returned" and not back.get("assignee")
        assert _act(peer, "sales", back, "assign", assignee="outside-replacement").status_code == 404
        assigned = _ok(_act(sales, "sales", back, "assign", assignee="outside-replacement"))
        assert not _orders(tracker, "tracker")
        result = _ok(_act(replacement, "tracker", assigned, "result", line=0, fixed=0, unfixed=5))
        if deactivate:
            staff = db.scalar(select(SysUser).where(SysUser.username == "outside-replacement"))
            staff.is_active = False
            db.commit()
        _ok(_act(admin, "admin", result, "dispose", line=0, result="unfixed", kind="retry", qty=5))
        orders = _orders(sales, "sales")
        retry = next(row for row in orders.values() if row.get("repairSource"))
        assert retry["mode"] == retry["route"] == "external"
        if deactivate:
            assert retry["stage"] == "needs_dispatch" and not retry.get("assignee")
            rejected = _act(sales, "sales", retry, "assign", assignee="outside-replacement")
            assert rejected.status_code == 422
            recovered = _ok(_act(sales, "sales", retry, "assign", assignee="outside-tracker"))
            assert recovered["stage"] == "in_progress" and recovered["assignee"] == "outside-tracker"
        else:
            assert retry["stage"] == "in_progress" and retry["assignee"] == "outside-replacement"
            assert retry["id"] in _orders(replacement, "tracker")


def test_internal_retry_after_manager_permission_loss_waits_for_a_replacement(db):
    with (
        _user(db, "retry-sales", "page_repair_order_sales") as sales,
        _user(db, "retry-manager", "page_repair_order_manager") as manager,
        _user(db, "retry-peer", "page_repair_order_manager") as peer,
        _user(db, "retry-tech", "page_repair_order_technician") as tech,
        _user(db, "retry-admin", "page_repair_order_disposition") as admin,
        _user(db, "retry-supervisor", "page_repair_order_supervisor") as supervisor,
    ):
        order = _ok(_command(sales, "/orders", "sales", _payload(manager="retry-manager")), 201)
        active = _ok(_act(manager, "manager", order, "assign", assignee="retry-tech"))
        result = _ok(_act(tech, "technician", active, "result", line=0, fixed=0, unfixed=5))
        account = db.scalar(select(SysUser).where(SysUser.username == "retry-manager"))
        account.perm_overrides = {**account.perm_overrides, "page_repair_order_manager": False}
        db.commit()
        _ok(_act(admin, "admin", result, "dispose", line=0, result="unfixed", kind="retry", qty=5))
        orders = _orders(sales, "sales")
        retry = next(row for row in orders.values() if row.get("repairSource"))
        assert retry["stage"] == "needs_dispatch" and retry["route"] == "managed"
        assert not retry.get("manager") and not retry.get("assignee")
        assert retry["id"] not in _orders(tech, "technician")
        rejected = _act(supervisor, "supervisor", retry, "dispatch", manager="retry-manager")
        assert rejected.status_code == 422
        back = _ok(_act(supervisor, "supervisor", retry, "dispatch", manager="retry-peer"))
        assert back["manager"] == "retry-peer" and back["stage"] == "awaiting_engineer"
        assert retry["id"] in _orders(peer, "manager")


def _withdraw(db, username, capability=None):
    account = db.scalar(select(SysUser).where(SysUser.username == username))
    if capability:
        account.perm_overrides = {**account.perm_overrides, capability: False}
    else:
        account.is_active = False
    db.commit()


@pytest.mark.parametrize("engineer_returns", [False, True])
def test_internal_midflight_loss_falls_back_to_the_next_valid_dispatcher(db, engineer_returns):
    with (
        _user(db, "loss-sales", "page_repair_order_sales") as sales,
        _user(db, "loss-manager", "page_repair_order_manager") as manager,
        _user(db, "loss-peer", "page_repair_order_manager") as peer,
        _user(db, "loss-tech", "page_repair_order_technician"),
        _user(db, "loss-next", "page_repair_order_technician") as replacement,
    ):
        order = _ok(_command(sales, "/orders", "sales", _payload(manager="loss-manager")), 201)
        active = _ok(_act(manager, "manager", order, "assign", assignee="loss-tech"))
        _withdraw(db, "loss-tech")
        waiting = _orders(manager, "manager")[order["id"]]
        assert waiting["stage"] == "awaiting_engineer" and waiting["version"] == active["version"]
        assert "loss-tech" in {event["username"] for event in waiting["history"]}
        active = _ok(_act(manager, "manager", waiting, "assign", assignee="loss-next"))
        assert active["stage"] == "in_progress" and active["assignee"] == "loss-next"

        _withdraw(db, "loss-manager", "page_repair_order_manager")
        assert _orders(sales, "sales")[order["id"]]["stage"] == "in_progress"
        if engineer_returns:
            back = _ok(_act(replacement, "technician", active, "return"))
            assert back["stage"] == "needs_dispatch"
            assert back["history"][-1]["event"] == "退回委内库，等待重新派工"
        else:
            _withdraw(db, "loss-next", "page_repair_order_technician")
        unstaffed = _orders(sales, "sales")[order["id"]]
        assert unstaffed["stage"] == "needs_dispatch"
        recovered = _ok(_act(sales, "sales", unstaffed, "dispatch", manager="loss-peer"))
        assert recovered["stage"] == "awaiting_engineer" and recovered["manager"] == "loss-peer"
        assert order["id"] in _orders(peer, "manager")


def test_external_midflight_loss_is_visible_to_creator_and_supervisor_for_reassignment(db):
    with (
        _user(db, "loss-sales", "page_repair_order_sales") as sales,
        _user(db, "loss-supervisor", "page_repair_order_supervisor") as supervisor,
        _user(db, "loss-tracker", "page_repair_order_tracker"),
        _user(db, "loss-replacement", "page_repair_order_tracker") as replacement,
    ):
        create = _payload("external", assignee="loss-tracker")
        order = _ok(_command(sales, "/orders", "sales", create), 201)
        _withdraw(db, "loss-tracker", "page_repair_order_tracker")
        assert _orders(sales, "sales")[order["id"]]["stage"] == "needs_dispatch"
        waiting = _orders(supervisor, "supervisor")[order["id"]]
        assert waiting["stage"] == "needs_dispatch"
        active = _ok(_act(supervisor, "supervisor", waiting, "assign", assignee="loss-replacement"))
        assert active["stage"] == "in_progress" and active["assignee"] == "loss-replacement"
        assert order["id"] in _orders(replacement, "tracker")
        assert _orders(sales, "sales")[order["id"]]["stage"] == "in_progress"


@pytest.mark.parametrize(("lost_permission", "replacement_role"), [
    (None, "tracker"),
    ("page_repair_order_technician", "technician"),
])
def test_legacy_midflight_loss_can_be_recovered_without_losing_prior_results(
    db, lost_permission, replacement_role,
):
    with (
        _user(db, "legacy-sales", "page_repair_order_sales") as sales,
        _user(db, "legacy-supervisor", "page_repair_order_supervisor") as supervisor,
        _user(db, "legacy-original", "page_repair_order_technician") as original,
        _user(db, "legacy-new", f"page_repair_order_{replacement_role}") as replacement,
    ):
        order = _legacy_order(db, "legacy-sales", "LEGACY", 3, technician="legacy-original")
        partial = _ok(_act(original, "technician", order, "result", line=0, fixed=1, unfixed=0))
        assert partial["stage"] == "in_progress"
        _withdraw(db, "legacy-original", lost_permission)
        waiting = _orders(supervisor, "supervisor")[order["id"]]
        assert waiting["stage"] == "needs_dispatch" and waiting["version"] == partial["version"]
        assert waiting["assignee"] == "legacy-original"
        change = {
            "mode": "external", "assignee": "legacy-new",
            "lines": [{"pn": "LEGACY", "qty": 3, "fixed": 1, "unfixed": 0}],
        }
        assert _act(sales, "sales", waiting, "edit", **change).status_code == 403
        active = _ok(_act(supervisor, "supervisor", waiting, "edit", **change))
        assert active["stage"] == "in_progress" and active["route"] == "assigned"
        assert active["assignee"] == "legacy-new"
        assert {event["username"] for event in active["history"]} >= {"legacy-original", "legacy-new"}
        if replacement_role == "tracker":
            # 不能用保留原委外承办人的方式使无维修权限的人承办委内。
            invalid = _act(supervisor, "supervisor", active, "edit", **{**change, "mode": "internal"})
            assert invalid.status_code == 422
        done = _ok(_act(replacement, replacement_role, active, "result", line=0, fixed=2, unfixed=0))
        assert done["stage"] == "pending_disposition" and done["lines"][0]["fixed"] == 3
        _withdraw(db, "legacy-new")
        assert _orders(supervisor, "supervisor")[order["id"]]["stage"] == "pending_disposition"


def test_legacy_external_return_can_be_assigned_to_a_tracker(db):
    with (
        _user(db, "legacy-supervisor", "page_repair_order_supervisor") as supervisor,
        _user(db, "legacy-original", "page_repair_order_technician") as original,
        _user(db, "legacy-tracker", "page_repair_order_tracker") as tracker,
    ):
        order = _legacy_order(db, "legacy-supervisor", "LEGACY", 3, technician="legacy-original")
        back = _ok(_act(original, "technician", order, "return"))
        assert back["stage"] == "returned"
        active = _ok(_act(supervisor, "supervisor", back, "assign", assignee="legacy-tracker"))
        assert active["stage"] == "in_progress" and active["assignee"] == "legacy-tracker"
        assert order["id"] in _orders(tracker, "tracker")


def test_external_retry_uses_current_tracker_after_partial_result_and_transfer(db):
    with (
        _user(db, "transfer-sales", "page_repair_order_sales") as sales,
        _user(db, "transfer-a", "page_repair_order_tracker") as first,
        _user(db, "transfer-b", "page_repair_order_tracker") as second,
        _user(db, "transfer-admin", "page_repair_order_disposition") as admin,
    ):
        body = _payload("external", assignee="transfer-a")
        order = _ok(_command(sales, "/orders", "sales", body), 201)
        partial = _ok(_act(first, "tracker", order, "result", line=0, fixed=0, unfixed=2))
        active = _ok(_act(sales, "sales", partial, "assign", assignee="transfer-b"))
        _ok(_act(admin, "admin", active, "dispose", line=0, result="unfixed", kind="retry", qty=2))
        following = _orders(second, "tracker")
        assert len(following) == 2 and not _orders(first, "tracker")
        parent = following[order["id"]]
        assert parent["stage"] == "in_progress" and parent["lines"][0]["unfixed"] == 2
        assert any(e["username"] == "transfer-a" and e["kind"] == "result" for e in parent["history"])
        retry = following[parent["lines"][0]["dispositions"][0]["retryOrderId"]]
        assert retry["repairSource"] == {"orderId": order["id"], "line": 0}
        assert retry["assignee"] == "transfer-b" and retry["lines"][0]["qty"] == 2
        finished = _ok(_act(second, "tracker", parent, "result", line=0, fixed=3, unfixed=0))
        assert finished["stage"] == "pending_disposition"


def test_completed_legacy_order_keeps_handler_through_corrections_and_retry(db):
    with (
        _user(db, "finished-supervisor", "page_repair_order_supervisor") as supervisor,
        _user(db, "finished-first", "page_repair_order_technician") as first,
        _user(db, "finished-next", "page_repair_order_tracker"),
        _user(db, "finished-admin", "page_repair_order_disposition") as admin,
    ):
        order = _legacy_order(db, "finished-supervisor", "OLD", 2, technician="finished-first")
        partial = _ok(_act(first, "technician", order, "result", line=0, fixed=0, unfixed=1))
        complete = {"mode": "external", "lines": [{"pn": "OLD", "qty": 2, "fixed": 0, "unfixed": 2}]}
        # 本次更正后已无可交接件数。
        assert _act(supervisor, "supervisor", partial, "edit", assignee="finished-next", **complete).status_code == 409
        pending = _ok(_act(first, "technician", partial, "result", line=0, fixed=0, unfixed=1))
        assert pending["stage"] == "pending_disposition"
        for assignee in ("finished-next", None):
            changed = _act(supervisor, "supervisor", pending, "edit", assignee=assignee, **complete)
            assert changed.status_code == 409, changed.text
        corrected = _ok(_act(supervisor, "supervisor", pending, "edit", note="补充说明", **complete))
        assert corrected["assignee"] == "finished-first" and corrected["note"] == "补充说明"
        _ok(_act(admin, "admin", corrected, "dispose", line=0, result="unfixed", kind="retry", qty=2))
        orders = _orders(supervisor, "supervisor")
        closed = orders[order["id"]]
        assert closed["stage"] == "completed"
        retry = orders[closed["lines"][0]["dispositions"][0]["retryOrderId"]]
        assert retry["assignee"] == "finished-first"
        # 已办完的历史单即使本次更正后重新出现余量，仍须先更正再按余量改派。
        reopened = {"mode": "external", "lines": [{"pn": "OLD", "qty": 3, "fixed": 0, "unfixed": 2}]}
        changed = _act(supervisor, "supervisor", closed, "edit", assignee="finished-next", **reopened)
        assert changed.status_code == 409, changed.text
        resumed = _ok(_act(supervisor, "supervisor", closed, "edit", **reopened))
        assert resumed["assignee"] == "finished-first" and resumed["stage"] == "in_progress"
        assigned = _ok(_act(supervisor, "supervisor", resumed, "edit", assignee="finished-next", **reopened))
        assert assigned["assignee"] == "finished-next" and assigned["lines"][0]["unfixed"] == 2
