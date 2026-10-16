"""投影失败预算、独立压缩提交与安全运维状态。"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError
from test_nocodb_bridge import get_row, setup
from test_nocodb_bridge import projection as projection
from test_nocodb_incremental import drain
from test_project_ledger import detail

from app.models import PN, SKU
from app.nocodb_bridge_models import NocoProjectionDeadLetter, NocoProjectionDirty
from app.services import nocodb_bridge


@pytest.mark.parametrize("sqlstate", [None, "57014"])
def test_event_failure_retries_three_times_without_blocking_next_entity(
    login_client, postgres_database, projection, users, monkeypatch, caplog, sqlstate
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
    with postgres_database.sessions.begin() as session:
        session.execute(update(SKU).where(SKU.pn_id == first).values(qty_on_hand=5))
        session.execute(update(SKU).where(SKU.pn_id == second).values(qty_on_hand=7))
    original = nocodb_bridge._project_dirty

    def fail_one(session, connection, mappings, item, **kwargs):
        if item.entity_id == first:
            if sqlstate:
                raise OperationalError(
                    "私有原格不能进入运维日志", {}, SimpleNamespace(sqlstate=sqlstate)
                )
            raise RuntimeError("私有原格不能进入运维日志")
        return original(session, connection, mappings, item, **kwargs)

    monkeypatch.setattr(nocodb_bridge, "_project_dirty", fail_one)
    category = "sqlstate_" + sqlstate if sqlstate else "RuntimeError"
    for attempt in (1, 2):
        assert nocodb_bridge.refresh_projection(
            postgres_database.sessions, projection[0], schema=projection[1]
        )
        with postgres_database.sessions() as session:
            pending = session.scalars(select(NocoProjectionDirty)).one()
            assert pending.entity_id == first and pending.failure_count == attempt
            assert pending.last_error_code == category
            assert pending.last_failed_at is not None
            assert session.scalar(select(func.count()).select_from(NocoProjectionDeadLetter)) == 0
    assert nocodb_bridge.refresh_projection(
        postgres_database.sessions, projection[0], schema=projection[1]
    )
    with postgres_database.sessions() as session:
        failed = session.scalars(select(NocoProjectionDeadLetter)).one()
        assert failed.entity_id == first and failed.failure_count == 3
        assert failed.error_code == category
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 0
    with projection[0].connect() as connection:
        quantities = dict(connection.execute(select(stock.c.pn, stock.c.shop_good_qty)).all())
    assert quantities == {"A": 1, "B": 7}
    assert "私有原格" not in caplog.text


def test_projection_outage_keeps_budget_but_compaction_is_committed(
    login_client, postgres_database, projection, users, monkeypatch
):
    _, _, _, target, _ = setup(
        login_client(),
        postgres_database,
        projection,
        users["admin"].id,
        rows=[detail("A")],
    )
    drain(postgres_database, projection)
    pn_id = get_row(projection, target, 2)["synced_pn_id"]
    with postgres_database.sessions.begin() as session:
        session.add_all(NocoProjectionDirty(kind="pn", entity_id=pn_id) for _ in range(3))

    def offline(*args, **kwargs):
        raise OperationalError(
            "not logged", {}, Exception("private DSN"), connection_invalidated=True
        )

    monkeypatch.setattr(nocodb_bridge, "_project_dirty", offline)
    with pytest.raises(OperationalError):
        nocodb_bridge.refresh_projection(
            postgres_database.sessions, projection[0], schema=projection[1]
        )
    with postgres_database.sessions() as session:
        pending = session.scalars(select(NocoProjectionDirty)).one()
        assert pending.entity_id == pn_id and pending.failure_count == 0
        assert pending.last_error_code is None
        assert session.scalar(select(func.count()).select_from(NocoProjectionDeadLetter)) == 0


def test_status_reports_backlog_and_dead_letters_without_private_values(postgres_database):
    with postgres_database.sessions.begin() as session:
        session.add(
            NocoProjectionDirty(
                kind="pn", entity_id=uuid4(), updated_at=nocodb_bridge.now() - timedelta(minutes=6)
            )
        )
        session.add(
            NocoProjectionDeadLetter(
                event_id=999, kind="pn", entity_id=uuid4(), error_code="RuntimeError"
            )
        )
    status = nocodb_bridge.projection_status(postgres_database.sessions)
    assert status["pending_count"] == 1
    assert status["oldest_pending_seconds"] >= 360
    assert status["dead_letter_count"] == 1
    assert set(status) == {"pending_count", "oldest_pending_seconds", "dead_letter_count"}


def test_worker_alerts_for_backlog_and_dead_letters_and_status_cli(
    postgres_database, monkeypatch, capsys, caplog
):
    from test_nocodb_revision import worker_cli

    with postgres_database.sessions.begin() as session:
        session.add(
            NocoProjectionDirty(
                kind="pn", entity_id=uuid4(), updated_at=nocodb_bridge.now() - timedelta(minutes=6)
            )
        )
        session.add(
            NocoProjectionDeadLetter(
                event_id=999, kind="pn", entity_id=uuid4(), error_code="RuntimeError"
            )
        )
    worker = worker_cli(monkeypatch, ["--once"], database=postgres_database)
    monkeypatch.setattr(worker, "refresh_projection", lambda *args, **kwargs: 0)
    monkeypatch.setattr(worker, "sync_one", lambda *args, **kwargs: False)
    worker.main()
    assert "库存投影积压告警" in caplog.text and "库存投影死信告警" in caplog.text
    worker = worker_cli(monkeypatch, ["--status"], database=postgres_database)
    monkeypatch.setattr(
        worker, "projection_engine", lambda *args: pytest.fail("status无需连接投影库")
    )
    worker.main()
    assert '"pending_count": 1' in capsys.readouterr().out


def test_empty_incremental_queue_can_downgrade_and_upgrade(postgres_database):
    from alembic import command
    from alembic.config import Config
    from conftest import ALEMBIC_CONFIG

    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        command.downgrade(config, "0020_manual_research")
        connection.commit()
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0020_manual_research"
        )
        command.upgrade(config, "head")
        connection.commit()
        definition = connection.scalar(
            text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname=current_schema() "
                "AND indexname='ix_pn_norm_c_id'"
            )
        )
        assert 'pn_norm COLLATE "C", id' in definition


def test_downgrade_rejects_active_writer_and_keeps_its_dirty_event(postgres_database, users):
    from alembic import command
    from alembic.config import Config
    from conftest import ALEMBIC_CONFIG

    # 0022 仅增删 users 列、无业务守卫；先显式回到 0021，让降级第一步就是 0021 的
    # NOWAIT 守卫，而不是先 ALTER users 等业务事务外键的 FOR KEY SHARE 到 statement_timeout。
    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        command.downgrade(config, "0021_nocodb_incremental")
        connection.commit()
    with postgres_database.sessions() as business:
        business.add(
            PN(
                pn_norm="DURING-DOWNGRADE",
                pn_display="DURING-DOWNGRADE",
                created_by=users["admin"].id,
            )
        )
        business.flush()
        with postgres_database.engine.connect() as connection:
            config = Config(str(ALEMBIC_CONFIG))
            config.attributes["connection"] = connection
            with pytest.raises(OperationalError) as failure:
                command.downgrade(config, "0020_manual_research")
            assert failure.value.orig.sqlstate == "55P03"
            assert "LOCK TABLE pn" in failure.value.statement
            connection.rollback()
        business.commit()
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(NocoProjectionDirty)) == 1
        # 拒绝降级后版本保持当前 head（此前 head 是 0021，目录导入后 head 会前移）。
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_current_head()
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == head


def test_upgrade_lock_timeout_rolls_back_without_changing_revision(postgres_database):
    from alembic import command
    from alembic.config import Config
    from conftest import ALEMBIC_CONFIG

    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        command.downgrade(config, "0020_manual_research")
        connection.commit()
        with postgres_database.engine.begin() as business:
            business.execute(text("LOCK TABLE pn IN ROW EXCLUSIVE MODE"))
            with pytest.raises(OperationalError) as failure:
                command.upgrade(config, "head")
            assert failure.value.orig.sqlstate == "55P03"
            connection.rollback()
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0020_manual_research"
            )
            assert connection.scalar(text("SELECT to_regclass('nocodb_projection_dirty')")) is None
            connection.rollback()
        command.upgrade(config, "head")
        connection.commit()
