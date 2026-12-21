"""切仓测试在随机 schema 执行。只有新仓投影能写余额，旧凭证仍可查重。"""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from test_collaboration import apply, imported, preview
from test_cycle_sell import _product

from app.cycle_sell_models import CycleSellDelivery
from app.models import PN, SKU, AliasMerge, StockTxn, now_utc
from app.services import alias_merges, cycle_sell
from app.services.inventory import adjust_stock, apply_opening
from app.services.pn_master_identity import is_pure_shell
from app.services.receipt_backfill import backfill_receipts
from app.services.xianguanjia import HeldPublisher
from app.stock_cutover import report
from app.stock_guard import LEGACY_DISABLED, project_balance
from app.warehouse_models import WarehouseBinding, WarehouseSku

pytestmark = pytest.mark.postgres


def enable(database, settings):
    database.configure_inventory(
        settings.model_copy(update={"inventree_enabled": True, "inventree_backend": "external"})
    )


def rejected(response):
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == LEGACY_DISABLED


def test_legacy_receipts_and_collaboration(
    postgres_settings, postgres_database, login_client, users
):
    client = login_client()
    archive, batch, content = imported(client)
    change = [("备件明细", 2, 6, "坏件")]
    move = preview(client, archive, change).json()["preview_id"]
    with postgres_database.sessions() as session:
        sku = session.scalar(select(SKU).where(SKU.qty_on_hand > 0))
    enable(postgres_database, postgres_settings)
    assert client.get("/api/imports/config").json()["configured"] is False
    assert client.get(f"/api/imports/{batch['id']}").status_code == 200
    assert client.get(f"/api/sku/{sku.id}/ledger").status_code == 200
    rejected(client.post("/api/imports/preview?filename=other.xlsx", content=content))
    rejected(client.post(f"/api/imports/{batch['id']}/confirm"))
    rejected(client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "旧单"}))
    rejected(
        client.post(
            f"/api/sku/{sku.id}/adjust",
            json=dict(quantity=0, expected_revision=sku.stock_revision, reason="更正"),
        )
    )
    rejected(client.post(f"/api/collaboration/previews/{move}/confirm"))
    rejected(preview(client, archive, change))
    # 仅改备注不涉及库存，保留协作与基础资料能力。
    apply(client, preview(client, archive, [("备件明细", 2, 13, "新备注")]))
    new_pn = client.post("/api/pn", json={"pn_display": "NEW-PN"})
    assert new_pn.status_code == 201
    assert len(new_pn.json()["skus"]) == 2
    with postgres_database.sessions() as session:
        assert session.get(SKU, sku.id).qty_on_hand == sku.qty_on_hand
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 3
        actor_id = users["admin"].id
        with pytest.raises(HTTPException, match="库房"):
            backfill_receipts(
                session, batch_id=uuid4(), content=content, actor_id=actor_id, apply=True
            )
        with pytest.raises(HTTPException, match="库房"):
            apply_opening(
                session,
                sku_id=sku.id,
                quantity=1,
                external_reference="x",
                actor_id=actor_id,
                reason="导入",
            )


def test_delayed_repair_and_old_merge_cannot_post(postgres_settings, postgres_database, users):
    pn_id = _product(postgres_database, users)
    target_id = _product(postgres_database, users, name="NEW-PN", part_id=72)
    sessions = postgres_database.sessions
    actor = users["admin"].id
    publisher = HeldPublisher()
    args = dict(unit_id=1, part_id=42, qty=2, condition_bucket="good", schema_version=2)
    posted = uuid4()
    cycle_sell.set_operator(sessions, actor, publisher)
    assert cycle_sell.receive(sessions, publisher, delivery_id=posted, **args).status == "applied"
    pending = uuid4()
    with sessions.begin() as session:
        session.add(
            CycleSellDelivery(
                delivery_id=pending, status="blocked", block_code="missing_operator", **args
            )
        )
        merge = AliasMerge(
            idempotency_key=uuid4(),
            source_pn_id=pn_id,
            target_pn_id=target_id,
            snapshot={},
            created_by=actor,
        )
        session.add(merge)
    enable(postgres_database, postgres_settings)
    assert cycle_sell.receive(sessions, publisher, delivery_id=posted, **args).status == "unchanged"
    assert (
        cycle_sell.receive(sessions, publisher, delivery_id=posted, **{**args, "qty": 1}).status
        == "conflict"
    )
    for delivery in (pending, uuid4()):
        with pytest.raises(HTTPException, match="库房"):
            cycle_sell.receive(sessions, publisher, delivery_id=delivery, **args)
    with pytest.raises(HTTPException, match="库房"):
        cycle_sell.set_operator(sessions, actor, publisher)
    with pytest.raises(HTTPException, match="库房"):
        cycle_sell.set_price(sessions, 42, "good", 10)
    history = cycle_sell.list_rows(sessions)
    assert history["total"] == 2 and not any(row["buyable"] for row in history["items"])
    assert not alias_merges.process_one_merge(sessions, None, None)
    result = report(sessions, limit=1)
    assert result["blocked"] and result["inventree_enabled"]
    assert result["blockers"]["pending_repairs"]["ids"] == [str(pending)]
    assert result["blockers"]["repair_ledger_mismatch"]["count"] == 0
    assert result["blockers"]["open_merges"]["ids"] == [str(merge.id)]
    assert result["review"]["unbound_with_stock"]["count"] == 1
    with sessions.begin() as session:
        assert session.scalar(select(func.count()).select_from(CycleSellDelivery)) == 2
        assert session.scalar(select(func.sum(StockTxn.qty))) == 2
        assert session.get(AliasMerge, merge.id).status == "queued"
        with pytest.raises(HTTPException, match="库房"):
            alias_merges.change_merge_state(session, merge.id, actor, cancel=False)
        with pytest.raises(HTTPException, match="库房"):
            alias_merges.publish_merge(session, merge.id, uuid4())
        with pytest.raises(HTTPException, match="库房"):
            alias_merges.queue_follow_merge(
                session, source_id=pn_id, target_id=target_id, actor_id=actor
            )


def test_database_projection_and_stale_worker(postgres_settings, postgres_database, users):
    pn_id = _product(postgres_database, users)
    actor = users["admin"].id
    sessions = postgres_database.sessions
    with sessions() as session:
        ids = session.scalars(select(SKU.id).where(SKU.pn_id == pn_id)).all()
    sku_id = ids[0]
    disabled_sql = [
        update(SKU).where(SKU.id == sku_id).values(qty_on_hand=1),
        update(SKU).where(SKU.id == sku_id).values(stock_revision=11),
        delete(SKU).where(SKU.id == sku_id),
        insert(StockTxn).values(
            sku_id=sku_id, kind="adjust", qty=1, balance_after=1, operator_id=actor, reason="旧任务"
        ),
    ]
    enable(postgres_database, postgres_settings)
    for statement in disabled_sql:
        with pytest.raises(IntegrityError, match="独立仓"), sessions.begin() as session:
            session.execute(statement)
    with sessions.begin() as session:
        session.add(
            WarehouseBinding(
                pn_id=pn_id,
                request_id=uuid4(),
                tracked=False,
                completed=False,
                created_by=actor,
                created_at=now_utc(),
                payload_hash="x" * 64,
            )
        )
    # 旧进程尚未重启或误关开关。绑定期间也不能跨过旧链路改库存。
    postgres_database.configure_inventory(postgres_settings)
    for statement in disabled_sql:
        with pytest.raises(IntegrityError, match="独立仓"), sessions.begin() as session:
            session.execute(statement)
    with pytest.raises(HTTPException, match="库房"), sessions.begin() as session:
        adjust_stock(
            session, sku_id=sku_id, actor_id=actor, quantity=1, expected_revision=0, reason="旧账"
        )
    with pytest.raises(IntegrityError, match="独立仓"), sessions.begin() as session:
        session.execute(update(PN).where(PN.id == pn_id).values(catalog_active=False))
    assert report(sessions, limit=0)["blockers"]["pending_bindings"] == {"count": 1, "ids": []}
    enable(postgres_database, postgres_settings)
    with sessions.begin() as session:
        assert not is_pure_shell(session, session.get(PN, pn_id))
        for item in ids:
            session.add(
                WarehouseSku(
                    sku_id=item,
                    tracked=False,
                    version=1,
                    on_hand=0,
                    available=0,
                    reserved=0,
                    updated_at=now_utc(),
                )
            )
        session.get(WarehouseBinding, pn_id).completed = True
    with sessions.begin() as session:
        sku = session.get(SKU, sku_id, with_for_update=True)
        sku.description = "独立维护的文案"
        row = session.get(WarehouseSku, sku_id)
        row.version, row.on_hand, row.available = 2, 3, 3
        session.flush()
        project_balance(session, sku, 3)
        assert sku.stock_revision == 1
        row.version, row.available, row.reserved = 3, 2, 1
        session.flush()
        project_balance(session, sku, 3)
        assert sku.stock_revision == 1
    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.execute(update(WarehouseSku).where(WarehouseSku.sku_id == sku_id).values(version=1))
    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.delete(session.get(WarehouseBinding, pn_id))
    postgres_database.configure_inventory(postgres_settings)
    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.execute(update(WarehouseSku).values(version=6))
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(StockTxn)) == 0
        assert session.get(SKU, sku_id).qty_on_hand == 3
        assert session.get(SKU, sku_id).description == "独立维护的文案"
    # 已重新启用旧模式的连接仍能处理从未接管的 PN。
    old_pn = _product(postgres_database, users, name="OLD", part_id=43)
    with sessions.begin() as session:
        other = session.scalar(select(SKU).where(SKU.pn_id == old_pn))
        apply_opening(
            session,
            sku_id=other.id,
            quantity=4,
            external_reference="old-test",
            actor_id=actor,
            reason="期初",
        )
    assert not report(sessions)["blocked"]


def test_older_write_waiting_on_registration_cannot_change_opening(
    postgres_settings, postgres_database, users
):
    """先启动的旧连接在绑定提交后醒来，必须看到新绑定。"""
    from concurrent.futures import Future, ThreadPoolExecutor
    from time import monotonic, sleep

    from sqlalchemy import text

    pn_id = _product(postgres_database, users)
    sessions = postgres_database.sessions
    enable(postgres_database, postgres_settings)

    identifier = Future()

    def older_write():
        with sessions(info={"inventree_enabled": False}) as old:
            identifier.set_result(old.scalar(text("SELECT pg_backend_pid()")))
            old.execute(update(SKU).where(SKU.pn_id == pn_id).values(qty_on_hand=1))
            old.commit()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with sessions.begin() as session:
            session.add(
                WarehouseBinding(
                    pn_id=pn_id,
                    request_id=uuid4(),
                    tracked=False,
                    completed=False,
                    created_by=users["admin"].id,
                    created_at=now_utc(),
                    payload_hash="x" * 64,
                )
            )
            session.flush()
            pending = pool.submit(older_write)
            pid = identifier.result(timeout=5)
            deadline = monotonic() + 3
            while not session.scalar(
                text("SELECT pg_backend_pid()=ANY(pg_blocking_pids(:pid))"), {"pid": pid}
            ):
                assert monotonic() < deadline, "旧写入没有等待 SKU 行锁"
                sleep(0.01)
        with pytest.raises(IntegrityError, match="独立仓"):
            pending.result(timeout=5)
    with sessions.begin() as session:
        assert session.scalar(select(func.sum(SKU.qty_on_hand))) == 0
        # 未完成且未入账时，明确拒绝才允许清理原绑定。
        session.delete(session.get(WarehouseBinding, pn_id))


def test_integrated_unbound_excel_and_repair(
    postgres_database, postgres_settings, login_client, users, test_app
):
    from unittest.mock import Mock

    from test_inventory import preview as preview_import
    from test_inventory import sku_for

    sessions = postgres_database.sessions
    client = login_client()
    actor = users["admin"].id
    _product(postgres_database, users, name="DEMO-PN")
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    batch = preview_import(client, test_app)
    assert client.get("/api/imports/config").json()["configured"]
    assert client.post(f"/api/imports/{batch['id']}/confirm").status_code == 200
    assert sku_for(client)["qty_on_hand"] == 3
    assert (
        client.post(f"/api/imports/{batch['id']}/revert", json={"reason": "核对"}).status_code
        == 200
    )
    assert sku_for(client)["qty_on_hand"] == 0
    publisher = Mock()
    cycle_sell.set_operator(sessions, actor, publisher)
    body = dict(
        delivery_id=uuid4(), unit_id=1, part_id=42, qty=2, condition_bucket="good", schema_version=2
    )
    assert cycle_sell.receive(sessions, publisher, **body).status == "applied"
    assert cycle_sell.receive(sessions, publisher, **body).status == "unchanged"
    publisher.publish.assert_not_called()
    sku = sku_for(client)
    assert sku["qty_on_hand"] == 2
    result = client.post(
        f"/api/sku/{sku['id']}/adjust",
        json=dict(quantity=1, expected_revision=sku["stock_revision"], reason="复核"),
    )
    assert result.status_code == 200, result.text
    mixed = preview_import(
        client,
        test_app,
        [
            dict(row_number=2, pn="DEMO-PN", grade="good"),
            dict(row_number=3, pn="NOT-CREATED", grade="good"),
        ],
        content=b"next",
    )
    pn = client.get("/api/pn/lookup?raw=DEMO-PN").json()
    assert client.get("/api/auth/me").json()["user"]["inventree_backend"] == "shop"
    assert client.get("/api/pn/" + pn["id"]).json()["warehouse_bound"] is False
    result = client.post(
        "/api/warehouse/bind",
        json={
            "request_id": str(uuid4()),
            "pn_id": pn["id"],
            "tracked": False,
            "opening": [dict(sku_id=sku["id"], location="A", quantity=1)],
        },
    )
    assert result.status_code == 200, result.text
    assert client.get("/api/pn/" + pn["id"]).json()["warehouse_bound"] is True
    assert client.post(f"/api/imports/{mixed['id']}/confirm").status_code == 409
    assert client.get("/api/pn/lookup?raw=NOT-CREATED").status_code == 404
    assert cycle_sell.receive(sessions, publisher, **body).status == "unchanged"
    with pytest.raises(HTTPException) as error:
        cycle_sell.receive(sessions, publisher, **dict(body, delivery_id=uuid4()))
    assert error.value.status_code == 409
    assert sku_for(client)["qty_on_hand"] == 1


def test_integrated_no_legacy_write_leak(postgres_database, postgres_settings, users):
    from sqlalchemy import text

    from app.stock_guard import post_unbound

    pn_id = _product(postgres_database, users)
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    with postgres_database.sessions.begin() as db:

        def mode():
            return db.scalar(text("SELECT current_setting('shop.inventree')"))

        assert mode() == "on"
        with pytest.raises(RuntimeError), post_unbound(db, [pn_id]):
            raise RuntimeError("abort")
        assert mode() == "on"
        with post_unbound(db, [pn_id]):
            assert mode() == "unbound"
        assert mode() == "on"
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(update(SKU).where(SKU.pn_id == pn_id).values(qty_on_hand=10))


def test_integrated_collaboration_rechecks_binding(
    postgres_database, postgres_settings, login_client
):
    client = login_client()
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    archive, _, _ = imported(client)
    apply(client, preview(client, archive, [("备件明细", 2, 6, "坏件")]))
    move = preview(client, archive, [("备件明细", 2, 6, "好件")], revision=1)
    assert move.status_code == 200, move.text
    pn = client.get("/api/pn/lookup?raw=B").json()
    result = client.post(
        "/api/warehouse/bind",
        json={
            "request_id": str(uuid4()),
            "pn_id": pn["id"],
            "tracked": False,
            "opening": [
                dict(sku_id=sku["id"], location="A", quantity=sku["qty_on_hand"])
                for sku in pn["skus"]
                if sku["qty_on_hand"]
            ],
        },
    )
    assert result.status_code == 200, result.text
    rejected(client.post(f"/api/collaboration/previews/{move.json()['preview_id']}/confirm"))
    rejected(preview(client, archive, [("备件明细", 2, 6, "好件")], revision=1))
    apply(client, preview(client, archive, [("备件明细", 2, 13, "已核对")], revision=1))


def test_integrated_pending_repairs_recheck_binding(
    postgres_database, postgres_settings, users, login_client
):
    client = login_client()
    pn = _product(postgres_database, users)
    _product(postgres_database, users, name="SECOND", part_id=43)
    sessions = postgres_database.sessions
    publisher = HeldPublisher()
    first, second = uuid4(), uuid4()
    for delivery_id, part_id in [(first, 42), (second, 43)]:
        result = cycle_sell.receive(
            sessions,
            publisher,
            delivery_id=delivery_id,
            unit_id=1,
            part_id=part_id,
            qty=2,
            condition_bucket="good",
            schema_version=2,
        )
        assert result.block_code == "missing_operator"
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    result = client.post(
        "/api/warehouse/bind",
        json={
            "request_id": str(uuid4()),
            "pn_id": str(pn),
            "tracked": False,
        },
    )
    assert result.status_code == 200, result.text
    cycle_sell.set_operator(sessions, users["admin"].id, publisher)
    with sessions() as db:
        assert db.get(CycleSellDelivery, first).block_code == "warehouse_managed"
        assert db.get(CycleSellDelivery, second).stock_applied
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 2
        assert db.scalar(select(func.sum(SKU.qty_on_hand)).where(SKU.pn_id == pn)) == 0


def test_integrated_first_delivery_and_operator_can_race(
    postgres_database, postgres_settings, users
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _product(postgres_database, users)
    sessions = postgres_database.sessions
    postgres_settings.inventree_enabled = True
    postgres_database.configure_inventory(postgres_settings)
    publisher = HeldPublisher()
    barrier = Barrier(3, timeout=10)

    def delivery():
        barrier.wait()
        cycle_sell.receive(
            sessions,
            publisher,
            delivery_id=uuid4(),
            unit_id=1,
            part_id=42,
            qty=2,
            condition_bucket="good",
            schema_version=2,
        )

    def set_operator():
        barrier.wait()
        cycle_sell.set_operator(sessions, users["admin"].id, publisher)

    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(task) for task in (delivery, delivery, set_operator)]
        for future in futures:
            future.result(timeout=10)
    with sessions() as db:
        assert db.scalar(select(func.sum(SKU.qty_on_hand))) == 4
        assert (
            db.scalar(
                select(func.count())
                .select_from(CycleSellDelivery)
                .where(CycleSellDelivery.stock_applied.is_(True))
            )
            == 2
        )
