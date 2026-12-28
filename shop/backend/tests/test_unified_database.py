"""D-0085。连接选项和离线迁移不依赖本机数据库。"""

from contextlib import nullcontext
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.config import Settings, get_settings
from app.db import Database


@pytest.mark.parametrize("unified", [False, True])
def test_shop_connection_options_keep_existing_limits_and_never_fall_back(unified):
    settings = Settings(
        unified_mode=unified,
        database_url="postgresql+psycopg://shop_app@localhost/test",
    )
    database = Database(settings)
    assert database.unified_mode is unified
    with database.sessions() as session:
        assert session.info["unified_mode"] is unified

    class BeforeConnect(Exception):
        pass

    @event.listens_for(database.engine, "do_connect")
    def capture_options(dialect, record, args, kwargs):
        options = kwargs["options"].split()
        assert "timezone=UTC" in options
        assert "statement_timeout=5000" in options
        assert [x for x in options if x.startswith("search_path=")] == (
            ["search_path=shop"] if unified else []
        )
        raise BeforeConnect

    try:
        with pytest.raises(BeforeConnect):
            database.ping()
    finally:
        database.dispose()


def test_shop_offline_migration_pins_owner_schema_and_version_table(monkeypatch):
    monkeypatch.setattr(get_settings(), "unified_mode", True)
    output = StringIO()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"), output_buffer=output)
    command.upgrade(cfg, "head", sql=True)
    sql = output.getvalue()
    version = sql.index("CREATE TABLE shop.alembic_version")
    assert sql.index("SET LOCAL ROLE shop_owner;") < version
    assert sql.index("SET LOCAL search_path TO shop;") < version
    assert "UPDATE shop.alembic_version" in sql
    assert "public.alembic_version" not in sql
    assert "public.gin_trgm_ops" in sql


@pytest.mark.parametrize("unified", [False, True])
def test_online_check_only_skips_default_version_table(monkeypatch, unified):
    # 走真实 check 入口，在建立 MigrationContext 前截获反射选项，不连接业务库。
    monkeypatch.setattr(get_settings(), "unified_mode", unified)
    monkeypatch.setattr(Engine, "connect", lambda self: nullcontext(object()))
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))

    class Configured(Exception):
        pass

    # Alembic 会根据 Python 方法签名生成 context.configure 代理。
    options = {}

    def configure(self, **kwargs):
        options.update(kwargs)
        raise Configured

    monkeypatch.setattr(EnvironmentContext, "configure", configure)
    with pytest.raises(Configured):
        command.check(cfg)
    assert options["version_table_schema"] == ("shop" if unified else None)
    include = options.get("include_name")
    if not unified:
        assert include is None
        return
    default = {"schema_name": None}
    assert not include("alembic_version", "table", default)
    assert include("alembic_version_probe", "table", default)
    assert include("unknown_business_table", "table", default)
    assert include("alembic_version", "column", default)
    assert include("alembic_version", "table", {"schema_name": "other"})
