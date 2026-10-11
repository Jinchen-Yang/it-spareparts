"""真实 PostgreSQL 测试只在显式提供本机测试连接串时运行。"""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db import Database
from app.main import create_app

pytestmark = pytest.mark.postgres
ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def postgres_settings():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("未设置 TEST_DATABASE_URL；仅运行不依赖 PostgreSQL 的离线测试")
    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("TEST_DATABASE_URL 只允许本机测试数据库")
    return Settings(database_url=url, app_env="test")


def test_real_postgres_readiness_and_utc(postgres_settings):
    with TestClient(create_app(postgres_settings)) as client:
        response = client.get("/api/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "checks": {"database": "ok"}}
        with client.app.state.database.engine.connect() as connection:
            assert connection.scalar(text("SHOW timezone")) == "UTC"


def test_baseline_upgrade_downgrade_and_replay(postgres_settings):
    database = Database(postgres_settings)
    schema = f"step0_test_{uuid4().hex}"
    try:
        with database.engine.connect() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET search_path TO "{schema}"'))
            connection.commit()
            config = Config(str(ALEMBIC_CONFIG))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                "0001_baseline"
            )
            assert inspect(connection).get_table_names(schema=schema) == ["alembic_version"]
            connection.commit()
            command.downgrade(config, "base")
            assert connection.scalar(text("SELECT count(*) FROM alembic_version")) == 0
            connection.commit()
            command.upgrade(config, "head")
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                "0001_baseline"
            )
    finally:
        with database.engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        database.dispose()
