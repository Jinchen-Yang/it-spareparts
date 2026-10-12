"""仓库内显式授权入口：幂等、原格可写、系统列及额外未映射列不可写。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError
from test_nocodb_bridge import projection as projection
from test_nocodb_bridge import setup
from test_nocodb_bridge import storage as storage

from app import nocodb_worker
from app.services.nocodb_projection import grant_mapped_editor


def test_explicit_grant_is_repeatable_and_revokes_all_nonraw_column_updates(
    login_client, postgres_database, projection, users
):
    engine, schema = projection
    _, _, _, target, stock = setup(login_client(), postgres_database, projection, users["admin"].id)
    role = "noco_grant_" + uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
            connection.execute(
                text(f'ALTER TABLE "{schema}"."{target.name}" ADD COLUMN extra_system text')
            )
            connection.execute(
                text(
                    f'GRANT UPDATE(good_unit, extra_system) ON "{schema}"."{target.name}" '
                    f'TO "{role}"'
                )
            )
        result = grant_mapped_editor(postgres_database.sessions, engine, role, schema=schema)
        assert (
            grant_mapped_editor(postgres_database.sessions, engine, role, schema=schema) == result
        )
        assert result["action"] == "grant_editor" and result["sheet_count"] == 2
        assert result["stock_read_only"] and result["system_columns_read_only"]
        with engine.begin() as connection:
            connection.execute(text(f'SET LOCAL ROLE "{role}"'))
            connection.execute(
                update(target).where(target.c.source_row_number == 2).values(c08="EXPLICIT-GRANT")
            )
        for statement in (
            update(target).values(good_unit=0),
            update(stock).values(shop_good_qty=999),
            text(f'UPDATE "{schema}"."{target.name}" SET extra_system=\'forbidden\''),
            target.delete(),
            target.insert().values(row_id=uuid4(), source_row_number=99),
        ):
            with pytest.raises(DBAPIError), engine.begin() as connection:
                connection.execute(text(f'SET LOCAL ROLE "{role}"'))
                connection.execute(statement)
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP OWNED BY "{role}"'))
            connection.execute(text(f'DROP ROLE "{role}"'))


def test_grant_without_bootstrap_fails_before_any_projection_change(postgres_database):
    class ForbiddenEngine:
        def begin(self):
            pytest.fail("没有映射不能授权投影")

    with pytest.raises(ValueError, match="bootstrap"):
        grant_mapped_editor(postgres_database.sessions, ForbiddenEngine(), "projection_editor")


def test_noinherit_membership_cannot_bypass_editor_protection_via_set_role(
    login_client, postgres_database, projection, users
):
    engine, schema = projection
    _, _, _, _, stock = setup(login_client(), postgres_database, projection, users["admin"].id)
    role, group = "noco_editor_" + uuid4().hex, "noco_group_" + uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOINHERIT'))
            connection.execute(text(f'CREATE ROLE "{group}" NOLOGIN'))
            connection.execute(text(f'GRANT UPDATE ON "{schema}"."{stock.name}" TO "{group}"'))
            connection.execute(text(f'GRANT "{group}" TO "{role}"'))
        with pytest.raises(ValueError, match="不属于其他角色"):
            grant_mapped_editor(postgres_database.sessions, engine, role, schema=schema)
        with engine.begin() as connection:
            assert not connection.scalar(
                text("SELECT has_schema_privilege(:role,:schema,'USAGE')"),
                {"role": role, "schema": schema},
            )
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP OWNED BY "{role}", "{group}"'))
            connection.execute(text(f'DROP ROLE "{role}", "{group}"'))


def _cli(monkeypatch, grant):
    from app.config import Settings

    database = SimpleNamespace(sessions=object(), dispose=lambda: None)
    projection = SimpleNamespace(dispose=lambda: None)
    monkeypatch.setattr(
        nocodb_worker,
        "get_settings",
        lambda: Settings(
            nocodb_projection_database_url="postgresql+psycopg://test/test_projection"
        ),
    )
    monkeypatch.setattr(nocodb_worker, "Database", lambda _: database)
    monkeypatch.setattr(nocodb_worker, "projection_engine", lambda *_: projection)
    monkeypatch.setattr(nocodb_worker, "grant_mapped_editor", grant)
    monkeypatch.setattr("sys.argv", ["nocodb_worker", "--grant-editor", "projection_editor"])
    return database, projection


def test_cli_grant_is_explicit_and_does_not_start_sync_or_bootstrap(monkeypatch, capsys):
    called = []
    result = {
        "action": "grant_editor",
        "role": "projection_editor",
        "sheet_count": 2,
        "editable_column_count": 15,
        "stock_read_only": True,
        "system_columns_read_only": True,
    }
    database, projection = _cli(monkeypatch, lambda *args: called.append(args) or result)
    for name in ("bootstrap", "refresh_projection", "sync_one"):
        monkeypatch.setattr(
            nocodb_worker, name, lambda *_args, **_kwargs: pytest.fail("授权不能触发数据处理")
        )
    nocodb_worker.main()
    assert called == [(database.sessions, projection, "projection_editor")]
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("role", ["projection_editor", ""])
def test_cli_grant_failure_is_nonzero_without_private_exception_text(
    monkeypatch, caplog, capsys, role
):
    def fail(*_):
        raise ValueError("private-password-and-raw-cell")

    _cli(monkeypatch, fail)
    monkeypatch.setattr("sys.argv", ["nocodb_worker", "--grant-editor", role])
    with pytest.raises(SystemExit) as error:
        nocodb_worker.main()
    assert error.value.code == 1
    assert "private-password-and-raw-cell" not in caplog.text + capsys.readouterr().out


def test_cli_grant_cannot_be_combined_with_background_once(monkeypatch):
    monkeypatch.setattr(
        "sys.argv", ["nocodb_worker", "--grant-editor", "projection_editor", "--once"]
    )
    with pytest.raises(SystemExit) as error:
        nocodb_worker.main()
    assert error.value.code == 2
