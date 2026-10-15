"""0020 切换前置通过真实 PostgreSQL 的迁移入口验证。"""

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ALEMBIC_CONFIG
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

WORKER_LOCK_KEY = 0x495453484F504149


@pytest.fixture
def migration_database(postgres_database):
    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0019_catalog_tasks")
        connection.commit()
    return postgres_database, config


def assert_pre_upgrade_schema(connection):
    assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
        "0019_catalog_tasks"
    )
    inspector = inspect(connection)
    assert "manual_research_request" not in inspector.get_table_names()
    assert "manual_request_id" not in {
        column["name"] for column in inspector.get_columns("agent_job")
    }
    assert "research_paused" not in {
        column["name"] for column in inspector.get_columns("catalog_queue_state")
    }


def test_upgrade_rejects_running_research_worker_before_any_ddl(migration_database):
    database, config = migration_database
    with database.engine.connect() as owner:
        assert owner.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
        )
        owner.commit()
        try:
            with database.engine.connect() as connection:
                config.attributes["connection"] = connection
                with pytest.raises(DBAPIError, match="请先停止.*research worker"):
                    command.upgrade(config, "0020_manual_research")
                connection.rollback()
                assert_pre_upgrade_schema(connection)
        finally:
            owner.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK_KEY})
            owner.commit()


def add_old_job(connection, *, kind="research", lease_seconds=600):
    job_id = uuid4()
    connection.execute(
        text("""
            INSERT INTO agent_job(
              id,kind,status,attempts,available_at,lease_token,locked_until,created_at,updated_at
            ) VALUES (
              :id,:kind,'running',1,now(),:lease_token,
              now() + :seconds * interval '1 second',now(),now()
            )
        """),
        {"id": job_id, "kind": kind, "lease_token": uuid4(), "seconds": lease_seconds},
    )
    return job_id


def test_upgrade_rejects_live_research_lease_even_without_worker(migration_database):
    database, config = migration_database
    with database.engine.begin() as connection:
        job_id = add_old_job(connection)
        before = dict(
            connection.execute(text("SELECT * FROM agent_job WHERE id=:id"), {"id": job_id})
            .mappings()
            .one()
        )
    with database.engine.connect() as connection:
        config.attributes["connection"] = connection
        with pytest.raises(DBAPIError, match="仍有未到期的研究任务"):
            command.upgrade(config, "0020_manual_research")
        connection.rollback()
        assert_pre_upgrade_schema(connection)
        after = dict(
            connection.execute(text("SELECT * FROM agent_job WHERE id=:id"), {"id": job_id})
            .mappings()
            .one()
        )
        assert after == before
    # 拒绝并回滚后不可泄漏会话锁或事务锁到连接池。
    with database.engine.connect() as contender:
        assert contender.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
        )
        contender.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK_KEY})


def test_upgrade_guards_until_commit_and_allows_expired_research_and_live_thumbnail(
    migration_database,
):
    database, config = migration_database
    with database.engine.begin() as connection:
        research_id = add_old_job(connection, lease_seconds=-1)
        thumbnail_id = add_old_job(connection, kind="thumbnail")
    with database.engine.connect() as connection, database.engine.connect() as contender:
        config.attributes["connection"] = connection
        transaction = connection.begin()
        command.upgrade(config, "0020_manual_research")
        assert not contender.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
        )
        contender.rollback()
        transaction.commit()
        assert contender.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
        )
        contender.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK_KEY})
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            "0020_manual_research"
        )
        research = connection.execute(
            text("SELECT status,lease_token,locked_until FROM agent_job WHERE id=:id"),
            {"id": research_id},
        ).one()
        assert tuple(research) == ("paused", None, None)
        thumbnail = connection.execute(
            text("SELECT status,lease_token,locked_until FROM agent_job WHERE id=:id"),
            {"id": thumbnail_id},
        ).one()
        assert thumbnail.status == "running"
        assert thumbnail.lease_token is not None and thumbnail.locked_until is not None
        assert connection.scalar(text("SELECT research_paused FROM catalog_queue_state")) is False
