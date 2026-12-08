"""业务测试在本机 PostgreSQL 的随机 schema 中运行，不修改公共表。"""

import os
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from pydantic import SecretStr
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db import Database
from app.main import create_app

ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"
PASSWORD = "test-password-123"


@pytest.fixture
def postgres_settings():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("未设置 TEST_DATABASE_URL；仅运行不依赖 PostgreSQL 的离线测试")
    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("TEST_DATABASE_URL 只允许本机测试数据库")
    # 凭据只在对应用例里打开。环境里残留的维修入库口令不能把默认用例变成 401。
    return Settings(database_url=url, app_env="test", cycle_sell_token_sha256=SecretStr(""))


@pytest.fixture
def postgres_database(postgres_settings):
    administration = Database(postgres_settings)
    database = Database(postgres_settings)
    schema = f"shop_test_{uuid4().hex}"

    @event.listens_for(database.engine, "do_connect")
    def use_test_schema(dialect, connection_record, arguments, parameters):
        parameters["options"] = parameters.get("options", "") + f" -c search_path={schema}"

    with administration.engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        with database.engine.connect() as connection:
            # CI 每例重建完整迁移链，DDL 在共享宿主机上可能超过应用的 5s 预算。
            # 仅初始建库事务放宽；commit/rollback 后连接仍回到原有 5s，锁门禁不变。
            connection.execute(text("SET LOCAL statement_timeout='30s'"))
            config = Config(str(ALEMBIC_CONFIG))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            connection.commit()
        database.test_schema = schema
        yield database
    finally:
        database.dispose()
        with administration.engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        administration.dispose()


@pytest.fixture(scope="session")
def password_hash():
    from app.auth import hash_password

    return hash_password(PASSWORD)


@pytest.fixture
def users(postgres_database, password_hash):
    from app.models import User

    with postgres_database.sessions() as session:
        users = {
            "admin": User(
                username="admin",
                display_name="管理员",
                role="admin",
                active=True,
                password_hash=password_hash,
            ),
            "staff": User(
                username="staff",
                display_name="员工",
                role="user",
                active=True,
                password_hash=password_hash,
            ),
        }
        session.add_all(users.values())
        session.commit()
        return users


@pytest.fixture
def test_app(postgres_settings, postgres_database, users):
    return create_app(postgres_settings, database=postgres_database)


@pytest.fixture
def client(test_app):
    with TestClient(test_app) as client:
        yield client


@pytest.fixture
def login_client(test_app):
    with ExitStack() as clients:

        def login(username="admin", password=PASSWORD):
            client = clients.enter_context(TestClient(test_app))
            response = client.post(
                "/api/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200, response.text
            client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
            return client

        yield login


@pytest.fixture(autouse=True)
def offline_provider_budget(monkeypatch):
    # 模型协议录制测试不依赖DB；真实跨连接预算在test_model_budget直接验证。
    # 只替换适配层导入引用，真实limiter实现仍可单独测试，生产无旁路。
    from contextlib import asynccontextmanager

    from app.agents import adapters
    from app.services import vision

    @asynccontextmanager
    async def unlimited(*args):
        yield

    monkeypatch.setattr(adapters, "provider_slot", unlimited)
    monkeypatch.setattr(vision, "provider_slot", unlimited)


@pytest.fixture(autouse=True)
def fresh_recognition_category_cache():
    # 每个用例独立数据库 schema；进程内品类列表缓存不得跨用例串库。
    from app.services.recognition_categories import reset_recognition_category_cache

    reset_recognition_category_cache()
    yield
    reset_recognition_category_cache()
