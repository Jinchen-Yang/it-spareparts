"""D-0085。主站旧迁移中的 public 存量检查与实际操作须落在同一 schema。"""

from contextlib import nullcontext
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from sqlalchemy.engine import Engine

from app.config import get_settings


@pytest.mark.parametrize("unified", [False, True])
def test_itsp_migration_role_and_schema(monkeypatch, unified):
    monkeypatch.setattr(get_settings(), "unified_mode", unified)
    output = StringIO()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"), output_buffer=output)
    # 历史并发索引会主动提交事务。只用 SET LOCAL 会让后续 DDL 退回安装账号。
    command.upgrade(cfg, "c9d4f2a6b8e1:d8f6a2c4b9e7", sql=True)
    sql = output.getvalue()
    if unified:
        commit = sql.index("COMMIT;")
        index = sql.index("CREATE INDEX CONCURRENTLY")
        version = sql.index("UPDATE public.alembic_version")
        assert sql.index("SET ROLE itsp_owner;") < commit < index < version
        assert sql.index("SET search_path TO public;") < commit
        assert version < sql.index("RESET ROLE;")
        assert version < sql.index("RESET search_path;")
    else:
        assert "SET ROLE" not in sql
        assert "UPDATE alembic_version" in sql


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
    assert options["version_table_schema"] == ("public" if unified else None)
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
