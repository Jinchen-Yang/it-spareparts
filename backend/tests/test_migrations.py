from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"


def test_all_migrations_render_postgresql_sql_without_a_database():
    output = StringIO()
    config = Config(str(ALEMBIC_CONFIG), output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE alembic_version" in sql
    assert ScriptDirectory.from_config(config).get_current_head() in sql
    for table in (
        "users",
        "auth_session",
        "pn",
        "sku",
        "image",
        "upload_session",
        "agent_job",
        "audit_log",
    ):
        assert f"CREATE TABLE {table}" in sql
