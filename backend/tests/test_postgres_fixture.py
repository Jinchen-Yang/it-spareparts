"""隔离建库允许较慢 DDL，应用会话仍执行原有数据库超时。"""

import pytest
from alembic import command
from sqlalchemy import text

pytestmark = pytest.mark.postgres


def test_migration_setup_timeout_is_transaction_local(request, monkeypatch):
    original = command.upgrade
    observed = []

    def observe(config, *args, **kwargs):
        connection = config.attributes["connection"]
        observed.append((
            connection.scalar(text("SHOW statement_timeout")),
            connection.scalar(text("SHOW lock_timeout")),
        ))
        return original(config, *args, **kwargs)

    monkeypatch.setattr(command, "upgrade", observe)
    # 在启动真实夹具之前安装观测点，而不是模拟其建库逻辑。
    database = request.getfixturevalue("postgres_database")
    assert observed == [("30s", "0")]
    with database.engine.connect() as connection:
        assert connection.scalar(text("SHOW statement_timeout")) == "5s"
        assert connection.scalar(text("SHOW lock_timeout")) == "0"
