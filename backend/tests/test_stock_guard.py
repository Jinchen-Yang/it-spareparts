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
    database.configure_inventory(settings.model_copy(update={"inventree_enabled": True}))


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
        with pytest.raises(HTTPException, match="独立仓"):
            backfill_receipts(
                session, batch_id=uuid4(), content=content, actor_id=actor_id, apply=True
            )
        with pytest.raises(HTTPException, match="独立仓"):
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
        with pytest.raises(HTTPException, match="独立仓"):
            cycle_sell.receive(sessions, publisher, delivery_id=delivery, **args)
    with pytest.raises(HTTPException, match="独立仓"):
        cycle_sell.set_operator(sessions, actor, publisher)
    with pytest.raises(HTTPException, match="独立仓"):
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
        with pytest.raises(HTTPException, match="独立仓"):
            alias_merges.change_merge_state(session, merge.id, actor, cancel=False)
        with pytest.raises(HTTPException, match="独立仓"):
            alias_merges.publish_merge(session, merge.id, uuid4())
        with pytest.raises(HTTPException, match="独立仓"):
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
    with pytest.raises(HTTPException, match="独立仓"), sessions.begin() as session:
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
