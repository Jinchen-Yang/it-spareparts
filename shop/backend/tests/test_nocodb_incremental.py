"""核心 dirty 持久化、两库提交间崩溃重放与草稿保护。"""

import pytest
from sqlalchemy import event, func, select, update
from test_collaboration import apply, preview
from test_nocodb_bridge import draft, get_row, setup
from test_nocodb_bridge import projection as projection
from test_project_ledger import detail

from app.models import PN, SKU
from app.nocodb_bridge_models import NocoProjectionDirty
from app.services.nocodb_bridge import refresh_projection


def drain(database, projection, **kwargs):
    total = 0
    while True:
        worked = refresh_projection(
            database.sessions, projection[0], schema=projection[1], **kwargs
        )
        if not worked:
            return total
        total += worked


def test_incremental_refresh_is_bounded_and_keeps_pending_draft(
    login_client, postgres_database, projection, users
):
    client = login_client()
    _, _, _, target, stock = setup(
        client, postgres_database, projection, users["admin"].id, rows=[detail("A")]
    )
    drain(postgres_database, projection)
    row = get_row(projection, target, 2)
    draft(projection, target, 2, c08="人工尚未同步的草稿")
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU)
            .where(SKU.pn_id == row["synced_pn_id"], SKU.grade == "good")
            .values(qty_on_hand=7)
        )
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(postgres_database.engine, "before_cursor_execute", capture)
    try:
        assert (
            refresh_projection(
                postgres_database.sessions, projection[0], schema=projection[1], batch_size=1
            )
            == 1
        )
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", capture)
    current = get_row(projection, target, 2)
    assert current["c08"] == "人工尚未同步的草稿"
    assert current["draft_version"] > current["processed_version"]
    assert current["sync_status"] == "pending"
    with projection[0].connect() as connection:
        value = (
            connection.execute(select(stock).where(stock.c.pn_id == row["synced_pn_id"]))
            .mappings()
            .one()
        )
        assert value["shop_good_qty"] == 7 and value["good_units"] == 1
    assert all("WHERE" in sql for sql in statements if "FROM pn" in sql or "FROM image" in sql)
    assert drain(postgres_database, projection) == 0


def test_projection_commit_then_ack_failure_replays_and_new_revision_is_not_lost(
    login_client, postgres_database, projection, users
):
    _, _, _, target, stock = setup(login_client(), postgres_database, projection, users["admin"].id)
    drain(postgres_database, projection)
    row = get_row(projection, target, 2)
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU)
            .where(SKU.pn_id == row["synced_pn_id"], SKU.grade == "good")
            .values(qty_on_hand=7)
        )

    def crash():
        raise RuntimeError("projection committed, ack unknown")

    with pytest.raises(RuntimeError):
        refresh_projection(
            postgres_database.sessions,
            projection[0],
            schema=projection[1],
            after_projection_commit=crash,
        )
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 1

    def change_after_read():
        with postgres_database.sessions.begin() as session:
            session.execute(
                update(SKU)
                .where(SKU.pn_id == row["synced_pn_id"], SKU.grade == "good")
                .values(qty_on_hand=9)
            )

    assert (
        refresh_projection(
            postgres_database.sessions,
            projection[0],
            schema=projection[1],
            after_projection_commit=change_after_read,
        )
        == 1
    )
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 1
    assert drain(postgres_database, projection) == 1
    with projection[0].connect() as connection:
        assert (
            connection.scalar(
                select(stock.c.shop_good_qty).where(stock.c.pn_id == row["synced_pn_id"])
            )
            == 9
        )


def test_core_rollback_does_not_publish_dirty(login_client, postgres_database, projection, users):
    _, _, _, target, _ = setup(login_client(), postgres_database, projection, users["admin"].id)
    drain(postgres_database, projection)
    with postgres_database.sessions() as session:
        session.execute(update(PN).values(pn_display="未提交的编号"))
        session.rollback()
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 0


def test_early_event_id_with_late_commit_is_not_skipped(
    login_client, postgres_database, projection, users
):
    _, _, _, target, stock = setup(
        login_client(),
        postgres_database,
        projection,
        users["admin"].id,
        rows=[detail("A"), detail("B")],
    )
    drain(postgres_database, projection)
    first_id = get_row(projection, target, 2)["synced_pn_id"]
    second_id = get_row(projection, target, 3)["synced_pn_id"]
    with postgres_database.sessions() as first:
        # 事务甲先取得dirty序号，尚未提交。
        first.execute(
            update(SKU).where(SKU.pn_id == first_id, SKU.grade == "good").values(qty_on_hand=5)
        )
        with postgres_database.sessions.begin() as second:
            second.execute(
                update(SKU).where(SKU.pn_id == second_id, SKU.grade == "good").values(qty_on_hand=7)
            )
        assert drain(postgres_database, projection) == 1
        first.commit()
    # 仍扫描未处理事件，不能把乙的序号当checkpoint越过甲。
    assert drain(postgres_database, projection) == 1
    with projection[0].connect() as connection:
        values = dict(connection.execute(select(stock.c.pn, stock.c.shop_good_qty)).all())
    assert values == {"A": 5, "B": 7}


def test_native_edit_after_projection_read_keeps_pending_status(
    login_client, postgres_database, projection, users
):
    client = login_client()
    archive, _, _, target, _ = setup(
        client, postgres_database, projection, users["admin"].id, rows=[detail("A")]
    )
    drain(postgres_database, projection)
    apply(client, preview(client, archive, [("备件明细", 2, 8, "NEW-PN")]))
    edited = False

    def edit_before_membership_update(connection, cursor, statement, parameters, context, many):
        nonlocal edited
        if (
            not edited
            and statement.lstrip().startswith("UPDATE")
            and target.name in statement
            and "synced_pn_id" in statement
        ):
            edited = True
            draft(projection, target, 2, c13="并发原生草稿")

    event.listen(projection[0], "before_cursor_execute", edit_before_membership_update)
    try:
        assert drain(postgres_database, projection)
    finally:
        event.remove(projection[0], "before_cursor_execute", edit_before_membership_update)
    assert edited
    row = get_row(projection, target, 2)
    assert row["c13"] == "并发原生草稿"
    assert row["draft_version"] > row["processed_version"]
    assert row["sync_status"] == "pending"


def test_pure_catalog_shell_is_not_projected_until_it_gains_stock(
    login_client, postgres_database, projection, users
):
    """目录导入配套门槛：零库存且无人工资料/图片/入库历史的 PN 不进库存投影。"""
    client = login_client()
    _, _, _, target, stock = setup(
        client, postgres_database, projection, users["admin"].id, rows=[detail("A")]
    )
    drain(postgres_database, projection)
    with postgres_database.sessions.begin() as session:
        shell = PN(
            pn_norm="PROJ-SHELL",
            pn_display="PROJ-SHELL",
            created_by=users["staff"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        stocked = PN(
            pn_norm="PROJ-STOCK",
            pn_display="PROJ-STOCK",
            created_by=users["staff"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add_all([shell, stocked])
        session.flush()
        session.execute(
            update(SKU).where(SKU.pn_id == stocked.id, SKU.grade == "good").values(qty_on_hand=3)
        )
    assert drain(postgres_database, projection) >= 1
    with projection[0].connect() as connection:
        shell_row = connection.execute(select(stock).where(stock.c.pn_id == shell.id)).first()
        stocked_row = (
            connection.execute(select(stock).where(stock.c.pn_id == stocked.id)).mappings().one()
        )
        assert shell_row is None  # 纯壳不生成 pn_stock 行
        assert stocked_row["shop_good_qty"] == 3
    # 壳日后入库：sku 触发器再发事件，届时自然进入投影。
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU).where(SKU.pn_id == shell.id, SKU.grade == "good").values(qty_on_hand=2)
        )
    assert drain(postgres_database, projection) >= 1
    with projection[0].connect() as connection:
        revived = (
            connection.execute(select(stock).where(stock.c.pn_id == shell.id)).mappings().one()
        )
        assert revived["shop_good_qty"] == 2 and revived["sync_status"] == "synced"


def test_gated_pn_with_legacy_projection_row_is_zeroed_not_left_stale(
    login_client, postgres_database, projection, users
):
    """升级前旧代码投影过的行，门槛生效后随下一次事件清零停用，不留陈旧 synced 行。"""
    client = login_client()
    _, _, _, _, stock = setup(
        client, postgres_database, projection, users["admin"].id, rows=[detail("A")]
    )
    drain(postgres_database, projection)
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="PROJ-LEGACY",
            pn_display="PROJ-LEGACY",
            created_by=users["staff"].id,
            manual_catalog={"brand": "人工品牌"},
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
        session.flush()
        pn_id = pn.id
    # 有历史人工资料 → 合格，正常投影（模拟升级前已存在 pn_stock 行的状态）。
    assert drain(postgres_database, projection) >= 1
    with projection[0].connect() as connection:
        row = connection.execute(select(stock).where(stock.c.pn_id == pn_id)).mappings().one()
        assert row["sync_status"] == "synced"
    # 人工资料清空后所有门槛腿都不再合格；catalog_active 变更再发一次 dirty。
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, pn_id)
        pn.manual_catalog = {}
        pn.catalog_active = False
    assert drain(postgres_database, projection) >= 1
    with projection[0].connect() as connection:
        row = connection.execute(select(stock).where(stock.c.pn_id == pn_id)).mappings().one()
        assert row["sync_status"] == "inactive" and row["shop_good_qty"] == 0
