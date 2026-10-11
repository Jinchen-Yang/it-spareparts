"""迁移与应用会话均使用同一隔离 schema；支持新增 revision 后重复执行。"""

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.db import Base
from app.main import create_app

pytestmark = pytest.mark.postgres
ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"


def test_real_postgres_readiness_and_utc(postgres_settings, postgres_database):
    with TestClient(create_app(postgres_settings, database=postgres_database)) as client:
        response = client.get("/api/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "checks": {"database": "ok"}}
        with postgres_database.engine.connect() as connection:
            assert connection.scalar(text("SHOW timezone")) == "UTC"
            assert connection.scalar(text("SELECT current_schema()")) == (
                postgres_database.test_schema
            )


def test_upgrade_downgrade_and_replay(postgres_database):
    with postgres_database.engine.connect() as connection:
        config = Config(str(ALEMBIC_CONFIG))
        config.attributes["connection"] = connection
        head = ScriptDirectory.from_config(config).get_current_head()
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
        tables = set(inspect(connection).get_table_names(schema=postgres_database.test_schema))
        assert {
            "users",
            "auth_session",
            "pn",
            "sku",
            "image",
            "upload_session",
            "agent_job",
            "audit_log",
            "alembic_version",
        } <= tables
        connection.commit()
        command.downgrade(config, "base")
        assert connection.scalar(text("SELECT count(*) FROM alembic_version")) == 0
        assert inspect(connection).get_table_names(schema=postgres_database.test_schema) == [
            "alembic_version"
        ]
        connection.commit()
        command.upgrade(config, "head")
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
        assert set(inspect(connection).get_table_names(schema=postgres_database.test_schema)) == (
            tables
        )
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []
