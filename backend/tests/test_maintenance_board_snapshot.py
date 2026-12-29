"""D-0087 项目级输入复用须与同一事务内的直接查询逐字段等价。"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.system import SysUser
from app.security import UserContext
from app.services import maintenance_boss_board as board
from tests.boss_board_helpers import add_ckd, assign, import_wbdd, make_project, set_costs
from tests.test_maintenance_boss_board_payment_complete import _collected, _contract


def _viewer(cost=True, profit=True):
    return UserContext(
        user_id="snapshot-reader", role="readonly",
        permissions={"page_maintenance": True, "data_purchase_cost": cost, "data_profit": profit},
    )


def _warm(db):
    from app.services import maintenance_board_store as store
    from app.services.maintenance_board_snapshot import build_rows

    db.commit()
    assert store.rebuild(db.get_bind(), build_rows, today=business_today(), force=True)
    return store


def _reader(db):
    engine = db.get_bind().execution_options(isolation_level="REPEATABLE READ")
    return Session(engine, info={"maintenance_snapshot": True})


def _direct(reader, **kwargs):
    reader.info["maintenance_snapshot"] = False
    try:
        return board.projects(reader, **kwargs)
    finally:
        reader.info["maintenance_snapshot"] = True


def test_source_health_and_order_facts_are_shared_only_for_valid_inputs(db, tmp_path, monkeypatch):
    project = make_project(db)
    pid = project.project_id
    order = import_wbdd(db, tmp_path, orders=1)[0]
    assign(db, order, project)
    _warm(db)
    params = {"project_id": pid, "user_ctx": _viewer()}
    wall = {"lifecycle": "ongoing", "sort": "cost_ratio", "user_ctx": _viewer()}
    with _reader(db) as reader:
        expected_wall = _direct(reader, **wall)
        reader.info["maintenance_snapshot"] = False
        expected_orders = board.project_orders(reader, **params)
        reader.info["maintenance_snapshot"] = True
        calls = []
        for module, name in [(board.maintenance_source_health, "source_health"),
                             (board.maintenance_boss_facts, "project_totals")]:
            def counted(*args, fn=getattr(module, name), **kwargs):
                calls.append(fn.__name__)
                return fn(*args, **kwargs)
            monkeypatch.setattr(module, name, counted)
        assert board.projects(reader, **wall) == expected_wall
        assert board.project_orders(reader, **params) == expected_orders
        assert not calls
    add_ckd(db, wbdd_no=order.order_no)
    db.commit()
    with _reader(db) as reader:
        assert board.projects(reader, **wall) == _direct(reader, **wall)
        assert calls.count("source_health") >= 2 and calls.count("project_totals") >= 2


def test_warm_wall_masks_per_request_and_only_reads_page_payloads(db, tmp_path, monkeypatch):
    # 两个项目展示成本率同为 10.0%，原始比值较高者恰好具有较大的项目 ID。
    a, b = sorted([make_project(db, "A"), make_project(db, "B")], key=lambda p: p.project_id)
    c = make_project(db, "C")
    d = make_project(db, "D")
    make_project(db, "空归档").is_active = False
    b.project_manager_id = "snapshot-manager"
    manager = SysUser(username=b.project_manager_id, role="readonly", password_hash="unused",
                      display_name="原经理")
    db.add(manager)
    a.business_type = c.business_type = "整体维保"
    b.business_type = "备件维保"
    db.commit()
    orders = import_wbdd(db, tmp_path, orders=5)
    for order, project in zip(orders, [a, b, c, d]):
        assign(db, order, project)
    d.is_active = False
    set_costs(db)
    add_ckd(db, wbdd_no=orders[1].order_no, qty="1.125")
    _contract(db, a, amount="1000.01")
    _collected(db, b, _contract(db, b), "1000")
    _contract(db, c, contract_no="SHARED")
    _contract(db, d, contract_no="SHARED")
    store = _warm(db)
    manager.display_name = "新经理"
    db.commit()
    allowed = {a.project_id, b.project_id, c.project_id}
    cases = [
        dict(sort="cost_ratio", page_size=1, page=page) for page in range(1, 6)
    ] + [
        dict(sort="cost_ratio", lifecycle="ongoing", business_type="overall",
             allowed_project_ids=allowed, has_activity=True),
        dict(lifecycle="payment_complete", q_text=b.project_code),
        dict(sort="cost_ratio", card_status_filter="normal", page_size=2),
        dict(allowed_project_ids=set()),
        *[dict(user_ctx=_viewer(cost, profit), lifecycle="ongoing", allowed_project_ids=allowed)
          for cost, profit in ((True, False), (False, True), (False, False))],
    ]
    for case in cases:
        case.setdefault("user_ctx", _viewer())
    with _reader(db) as reader:
        expected = [_direct(reader, **case) for case in cases]
        first = expected[0]["rows"]
        assert expected[0]["total"] == 4
        assert first[0]["project_id"] == board.UNASSIGNED_BUCKET
        assert first[1]["project_id"] == b.project_id
        assert first[1]["project_manager"] == "新经理"
        assert first[1]["shipped_qty"]["value"] == Decimal("1.125")
        assert expected[1]["rows"][0]["project_id"] == a.project_id
        assert any(result["rows"][0]["is_archived"] for result in expected[2:4])
        assert all(result["rows"][0]["contract_shared"] for result in expected[2:4])
        fetched = []
        load = store.load_rows

        def track(db, *, today, project_ids):
            fetched.extend(project_ids)
            return load(db, today=today, project_ids=project_ids)

        def forbidden(*args, **kwargs):
            pytest.fail("预热命中仍重新扫描项目事实")

        monkeypatch.setattr(store, "load_rows", track)
        for name in ("project_quantities", "_card_contracts", "_card_collections",
                     "_cost_bundles_by_project", "_card_receipt_rates"):
            monkeypatch.setattr(board, name, forbidden)
        for case, reference in zip(cases, expected, strict=True):
            fetched.clear()
            assert board.projects(reader, **case) == reference
            if "page" in case:
                assert fetched == [row["project_id"] for row in reference["rows"]
                                   if row["project_id"] != board.UNASSIGNED_BUCKET]
        with pytest.raises(board.BoardCostContractNotPermitted):
            board.projects(reader, user_ctx=_viewer(False, True), sort="cost_ratio")
        with pytest.raises(board.BoardCostContractNotPermitted):
            board.projects(reader, user_ctx=_viewer(True, False), lifecycle="payment_complete")


def test_dirty_membership_recomputes_only_missing_projects_in_one_batch(db, monkeypatch):
    a, b, c = [make_project(db, code) for code in "ABC"]
    ca, cb, cc = [_contract(db, project) for project in (a, b, c)]
    _collected(db, c, cc, "1000")
    _warm(db)
    _collected(db, a, ca, "1000")
    _collected(db, b, cb, "999")
    db.commit()
    args = dict(user_ctx=_viewer(), lifecycle="payment_complete", sort="cost_ratio")
    batches = []
    contracts = board._card_contracts

    def track(db, project_ids, **kwargs):
        batches.append(set(project_ids))
        return contracts(db, project_ids, **kwargs)

    with _reader(db) as reader:
        expected = _direct(reader, **args)
        assert expected["total"] == 2
        monkeypatch.setattr(board, "_card_contracts", track)
        assert board.projects(reader, **args) == expected
        assert batches == [{a.project_id, b.project_id}]


def test_cross_project_contract_collision_and_explicit_window_use_current_facts(db, tmp_path):
    a, b = [make_project(db, code) for code in "AB"]
    assign(db, import_wbdd(db, tmp_path)[0], a)
    set_costs(db)
    _collected(db, a, _contract(db, a, contract_no="DUP"), "1000")
    _warm(db)
    _contract(db, b, contract_no="DUP")
    db.commit()
    args = dict(user_ctx=_viewer(), allowed_project_ids={a.project_id}, sort="cost_ratio")
    with _reader(db) as reader:
        for extra in ({}, {"lifecycle": "ongoing"}, {"lifecycle": "payment_complete"},
                      {"date_from": date(2020, 1, 1), "date_to": date(2020, 2, 1)}):
            expected = _direct(reader, **args, **extra)
            assert board.projects(reader, **args, **extra) == expected
            if expected["rows"]:
                assert expected["rows"][0]["contract_shared"]


def test_snapshot_requires_opted_in_repeatable_read_and_current_business_day(db, monkeypatch):
    project = make_project(db, "跨日")
    _contract(db, project).effective_from = business_today() + timedelta(days=1)
    store = _warm(db)
    args = dict(user_ctx=_viewer(), sort="cost_ratio", allowed_project_ids={project.project_id})
    tomorrow = business_today() + timedelta(days=1)

    def forbidden(*args, **kwargs):
        pytest.fail("未开启、一致性不足或显式日期时不能读取项目快照")

    with monkeypatch.context() as patch:
        patch.setattr(store, "load_rows", forbidden)
        patch.setattr(store, "load_signals", forbidden)
        with _reader(db) as reader:
            reference = _direct(reader, **args)
            board.projects(reader, **args, date_from=date(2020, 1, 1))
        engine = db.get_bind().execution_options(isolation_level="READ COMMITTED")
        with Session(engine, info={"maintenance_snapshot": True}) as reader:
            assert board.projects(reader, **args) == reference
    monkeypatch.setattr(board, "business_today", lambda: tomorrow)
    with _reader(db) as reader:
        expected = _direct(reader, **args)
        assert expected != reference
        assert board.projects(reader, **args) == expected


def test_contract_numbers_keep_effective_date_then_relation_order_across_batch_sizes(db):
    project = make_project(db, "同日三份合同")
    other = make_project(db, "其他项目")
    _contract(db, other)
    for index, number in ((3, "B"), (2, "A"), (1, "C"), (4, "EARLY")):
        relation = _contract(db, project, contract_no=number)
        relation.project_contract_id = f"{index:036d}"
        if number == "EARLY":
            relation.effective_from = date(2019, 1, 1)
    _warm(db)
    with _reader(db) as reader:
        args = dict(user_ctx=_viewer(), allowed_project_ids={project.project_id})
        expected = _direct(reader, **args)
        assert expected["rows"][0]["contract_nos"] == ["EARLY", "C", "A", "B"]
        assert board.projects(reader, **args) == expected


def test_tombstone_cutover_matches_live_counts_costs_and_order_drilldown(db, tmp_path, monkeypatch):
    from app.config import get_settings
    from tests.test_site_issue_demand_candidates_api import _tombstone

    project = make_project(db)
    order = import_wbdd(db, tmp_path)[0]
    assign(db, order, project)
    set_costs(db, amount="19.99")
    pid = project.project_id
    args = dict(user_ctx=_viewer(), allowed_project_ids={pid})
    settings = get_settings()
    monkeypatch.setattr(settings, "maintenance_cutover_enabled", False)
    store = _warm(db)
    before = store.read_token(db)
    _tombstone(db, order)
    assert store.read_token(db) != before

    # Beta 删除先保持原稳定版口径。正式切换后，冷查与已预热读都要同步排除。
    for cutover, count in ((False, 1), (True, 0)):
        monkeypatch.setattr(settings, "maintenance_cutover_enabled", cutover)
        for warmed in (False, True):
            if warmed:
                _warm(db)
            with _reader(db) as reader:
                response = board.projects(reader, **args)
                assert response == _direct(reader, **args)
                card = response["rows"][0]
                assert card["orders_ytd"]["value"] == count
                cost = card["known_apply_cost_inc_tax"]["value"]
                assert cost["known_amount"] == (Decimal("19.99") if count else None)
                orders = board.project_orders(reader, user_ctx=_viewer(), project_id=pid)
                assert orders["total"] == count
