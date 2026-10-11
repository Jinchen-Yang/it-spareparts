from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config

ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"


def test_baseline_renders_postgresql_sql_without_a_database():
    output = StringIO()
    config = Config(str(ALEMBIC_CONFIG), output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE alembic_version" in sql
    assert "0001_baseline" in sql
    assert "CREATE TABLE pn" not in sql
