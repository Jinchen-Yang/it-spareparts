"""PR45复审：有界重复压缩、毒事件隔离及显式重发布。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import event, func, select, text, update
from test_collaboration import imported
from test_nocodb_bridge import draft, get_row, setup
from test_nocodb_bridge import projection as projection
from test_nocodb_incremental import drain
from test_project_ledger import detail

from app.models import SKU
from app.nocodb_bridge_models import NocoProjectionDeadLetter, NocoProjectionDirty, NocoSheet
from app.services.nocodb_bridge import refresh_projection


def worker_cli(monkeypatch, arguments, *, database=None, actor_id=None):
    from app import nocodb_worker

    monkeypatch.setattr("sys.argv", ["nocodb_worker", *arguments])
    monkeypatch.setattr(
        nocodb_worker,
        "get_settings",
        lambda: SimpleNamespace(
            nocodb_projection_database_url=SecretStr("postgresql://unused/projection"),
            database_url=SecretStr("postgresql://unused/core"),
            nocodb_bridge_actor_id=actor_id or uuid4(),
            nocodb_shop_origin=None,
            log_level="WARNING",
            nocodb_bridge_poll_seconds=2,
        ),
    )
    monkeypatch.setattr(
        nocodb_worker,
        "Database",
        lambda settings: (
            database
            or SimpleNamespace(
                sessions=None,
                dispose=lambda: None,
            )
        ),
    )
    monkeypatch.setattr(
        nocodb_worker,
        "projection_engine",
        lambda *args: SimpleNamespace(
            dispose=lambda: None,
        ),
    )
    monkeypatch.setattr(nocodb_worker.signal, "signal", lambda *args: None)
    return nocodb_worker


def test_worker_runs_native_sync_when_projection_fails(monkeypatch, caplog):
    worker = worker_cli(monkeypatch, ["--once"])
    synced = []

    def fail(*args, **kwargs):
        raise ValueError("私有原格不能进入日志")

    monkeypatch.setattr(worker, "refresh_projection", fail)
    monkeypatch.setattr(worker, "sync_one", lambda *args, **kwargs: synced.append(True))
    worker.main()
    assert synced == [True]
    assert "私有原格" not in caplog.text


def test_republish_cli_is_bounded_preserves_drafts_and_dead_letter_audit(
    login_client,
    postgres_database,
    projection,
    users,
    monkeypatch,
    capsys,
):
    client = login_client()
    _, _, _, target, stock = setup(
        client,
        postgres_database,
        projection,
        users["admin"].id,
        rows=[detail("A"), detail("B")],
    )
    # 新档案留在商城；全量重发布不能替管理员bootstrap它。
    imported(client, rows=[detail("UNMAPPED")])
    drain(postgres_database, projection)
    draft(projection, target, 2, c08="尚未同步的原生草稿")
    deleted_pn = uuid4()
    with postgres_database.sessions.begin() as session:
        mappings_before = session.scalar(select(func.count()).select_from(NocoSheet))
        session.add(
            NocoProjectionDeadLetter(
                event_id=999999,
                kind="pn",
                entity_id=deleted_pn,
                error_code="ValueError",
            )
        )
    with projection[0].begin() as connection:
        connection.execute(update(stock).values(shop_good_qty=999))
        # 已删除的核心PN只剩死信身份；重发布也应将旧投影停用归零。
        connection.execute(
            stock.insert().values(
                pn_id=deleted_pn,
                pn="DELETED",
                shop_good_qty=2,
            )
        )
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().startswith("SELECT") and (
            "FROM pn" in statement
            or "FROM nocodb_row_state" in statement
            or "FROM nocodb_projection_dead_letter" in statement
            and "max(" not in statement
        ):
            statements.append(statement)

    worker = worker_cli(
        monkeypatch,
        ["--republish", "--batch-size", "1"],
        database=postgres_database,
        actor_id=users["admin"].id,
    )
    event.listen(postgres_database.engine, "before_cursor_execute", capture)
    try:
        worker.main()
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", capture)
    # 两张已登记表包括表头：备件明细3行、台账2行。
    result = json.loads(capsys.readouterr().out)
    assert result["pn"] == 3 and result["row"] == 5
    assert statements and all("LIMIT" in statement for statement in statements)
    assert drain(postgres_database, projection)
    with projection[0].connect() as connection:
        assert dict(connection.execute(select(stock.c.pn, stock.c.shop_good_qty)).all()) == {
            "A": 1,
            "B": 1,
            "UNMAPPED": 1,
            "DELETED": 0,
        }
        assert (
            connection.scalar(
                select(stock.c.sync_status).where(
                    stock.c.pn_id == deleted_pn,
                )
            )
            == "inactive"
        )
    current = get_row(projection, target, 2)
    assert current["c08"] == "尚未同步的原生草稿" and current["sync_status"] == "pending"
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoSheet)) == mappings_before
        assert session.get(NocoProjectionDeadLetter, 999999).error_code == "ValueError"


def test_republish_cli_requires_active_admin(postgres_database, users, monkeypatch, caplog):
    worker = worker_cli(
        monkeypatch,
        ["--republish"],
        database=postgres_database,
        actor_id=users["staff"].id,
    )
    with pytest.raises(SystemExit) as stopped:
        worker.main()
    assert stopped.value.code == 1
    assert "全量重发布未完成" in caplog.text
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 0


def test_projection_lock_timeout_keeps_event_for_retry(
    login_client,
    postgres_database,
    projection,
    users,
):
    _, _, _, target, stock = setup(
        login_client(),
        postgres_database,
        projection,
        users["admin"].id,
        rows=[detail("A")],
    )
    drain(postgres_database, projection)
    pn_id = get_row(projection, target, 2)["synced_pn_id"]
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU).where(SKU.pn_id == pn_id, SKU.grade == "good").values(qty_on_hand=5)
        )

    def set_timeout(connection):
        connection.exec_driver_sql("SET LOCAL lock_timeout='100ms'")

    with projection[0].begin() as blocker:
        blocker.execute(select(stock).with_for_update()).all()
        event.listen(projection[0], "begin", set_timeout)
        try:
            assert refresh_projection(
                postgres_database.sessions, projection[0], schema=projection[1]
            )
        finally:
            event.remove(projection[0], "begin", set_timeout)
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 1
        assert session.scalar(select(NocoProjectionDirty.failure_count)) == 1
        assert session.scalar(select(func.count()).select_from(NocoProjectionDeadLetter)) == 0
    assert drain(postgres_database, projection) == 1
    with projection[0].connect() as connection:
        assert connection.scalar(select(stock.c.shop_good_qty).where(stock.c.pn_id == pn_id)) == 5


def test_dead_letter_audit_blocks_downgrade_with_empty_dirty_queue(postgres_database):
    from alembic import command
    from alembic.config import Config
    from conftest import ALEMBIC_CONFIG

    with postgres_database.sessions.begin() as session:
        session.add(
            NocoProjectionDeadLetter(
                event_id=1,
                kind="pn",
                entity_id=uuid4(),
                error_code="sqlstate_23514",
            )
        )
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 0
    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        # 0022 仅增删 users 列、无业务守卫；先显式回到 0021，让守卫拒绝后的回滚
        # 停在本用例负责的 0021→0020 边界，而不是停在更高的 head。
        command.downgrade(config, "0021_nocodb_incremental")
        connection.commit()
        with pytest.raises(RuntimeError, match="仍有投影失败审计"):
            command.downgrade(config, "0020_manual_research")
        connection.rollback()
    with postgres_database.sessions() as session:
        assert session.get(NocoProjectionDeadLetter, 1).error_code == "sqlstate_23514"
        # 拒绝降级后整个事务回滚，版本保持当前 head（head 会随新迁移前移）。
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_current_head()
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == head


def test_unmapped_projection_keeps_one_pending_revision_per_entity(postgres_database):
    first, second = uuid4(), uuid4()
    with postgres_database.sessions.begin() as session:
        session.add_all(
            NocoProjectionDirty(kind=kind, entity_id=identity)
            for kind, identity in [("pn", first)] * 7 + [("row", second)] * 5
        )
    # 没有bootstrap映射时不访问独立库，保留每实体最新可见代表；每轮至多删两条。
    assert refresh_projection(postgres_database.sessions, None, batch_size=2) == 2
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 10
    while refresh_projection(postgres_database.sessions, None, batch_size=2):
        pass
    with postgres_database.sessions() as session:
        events = session.scalars(select(NocoProjectionDirty)).all()
    assert {(item.kind, item.entity_id) for item in events} == {("pn", first), ("row", second)}
    assert len(events) == 2


def test_poison_projection_event_is_dead_lettered_and_next_entity_runs(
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
    first = get_row(projection, target, 2)["synced_pn_id"]
    second = get_row(projection, target, 3)["synced_pn_id"]
    with projection[0].begin() as connection:
        connection.execute(
            text(
                f'ALTER TABLE "{projection[1]}".pn_stock ADD CONSTRAINT bad_event '
                "CHECK (pn <> 'A' OR shop_good_qty <> 5)"
            )
        )
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU).where(SKU.pn_id == first, SKU.grade == "good").values(qty_on_hand=5)
        )
        session.execute(
            update(SKU).where(SKU.pn_id == second, SKU.grade == "good").values(qty_on_hand=7)
        )
    assert refresh_projection(postgres_database.sessions, projection[0], schema=projection[1]) == 2
    for attempt in (1, 2):
        with postgres_database.sessions() as session:
            assert session.scalar(select(NocoProjectionDirty.failure_count)) == attempt
            assert session.scalar(select(func.count()).select_from(NocoProjectionDeadLetter)) == 0
        assert (
            refresh_projection(postgres_database.sessions, projection[0], schema=projection[1]) == 1
        )
    with projection[0].connect() as connection:
        values = dict(connection.execute(select(stock.c.pn, stock.c.shop_good_qty)).all())
    assert values == {"A": 1, "B": 7}
    with postgres_database.sessions() as session:
        failed = session.execute(
            text("SELECT kind, entity_id, error_code FROM nocodb_projection_dead_letter")
        ).one()
        assert tuple(failed) == ("pn", first, "sqlstate_23514")
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 0
