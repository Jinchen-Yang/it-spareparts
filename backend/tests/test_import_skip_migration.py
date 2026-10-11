"""验证既有批次升级兼容、报告不被降级删除和零行批次的数据库约束。"""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError

from app.models import ImportBatch

ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"
SKIPPED = [{"row_number": 3, "reason_code": "missing_pn_and_grade"}]


def migration_config(connection):
    config = Config(str(ALEMBIC_CONFIG))
    config.attributes["connection"] = connection
    return config


def test_upgrade_existing_batches_preserves_rows_and_defaults_to_no_skips(postgres_database, users):
    batch_id = uuid4()
    with postgres_database.engine.connect() as connection:
        config = migration_config(connection)
        command.downgrade(config, "0008_alias_merges")
        connection.execute(
            text(
                """
                INSERT INTO import_batch
                    (id, file_name, file_sha256, adapter_version, rows, summary, status,
                     created_by, created_at, applied_at)
                VALUES
                    (:id, 'legacy.xlsx', :digest, 'project-ledger-v1', 2,
                     CAST(:summary AS jsonb),
                     'applied', :actor, NOW(), NOW())
                """
            ),
            {
                "id": batch_id,
                "digest": "a" * 64,
                "actor": users["admin"].id,
                "summary": '[{"pn":"DEMO","grade":"good","quantity":2}]',
            },
        )
        command.upgrade(config, "head")
        connection.commit()
    with postgres_database.sessions() as database:
        batch = database.get(ImportBatch, batch_id)
        assert batch.rows == 2 and batch.skipped_count == 0 and batch.total_rows == 2
        assert batch.status == "applied" and batch.applied_at is not None
        assert batch.file_sha256 == "a" * 64 and batch.adapter_version == "project-ledger-v1"
        assert batch.summary == [{"pn": "DEMO", "grade": "good", "quantity": 2}]
        # 默认查询只取计数，避免历史列表载入每批完整报告。
        assert "skipped_rows" in inspect(batch).unloaded
        assert batch.skipped_rows == []
    with postgres_database.engine.connect() as connection:
        config = migration_config(connection)
        command.downgrade(config, "0008_alias_merges")
        command.upgrade(config, "head")
        connection.commit()
    with postgres_database.sessions() as database:
        assert database.get(ImportBatch, batch_id).total_rows == 2


@pytest.mark.parametrize("rows", [0, 2])
def test_downgrade_refuses_to_delete_any_skip_report(postgres_database, users, rows):
    with postgres_database.sessions.begin() as database:
        batch = ImportBatch(
            file_name="skip.xlsx",
            file_sha256="b" * 64,
            adapter_version="project-ledger-v2",
            rows=rows,
            summary=[],
            skipped_rows=SKIPPED,
            created_by=users["admin"].id,
        )
        database.add(batch)
        database.flush()
        batch_id = batch.id
    with postgres_database.engine.connect() as connection:
        config = migration_config(connection)
        original_revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
        with pytest.raises(DBAPIError, match="不能降级删除审计报告"):
            command.downgrade(config, "0008_alias_merges")
        connection.rollback()
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version")) == original_revision
        )
    with postgres_database.sessions() as database:
        batch = database.get(ImportBatch, batch_id)
        assert batch.rows == rows and batch.skipped_rows == SKIPPED
        assert batch.skipped_count == 1 and batch.total_rows == rows + 1


@pytest.mark.parametrize(
    "rows,skipped,status",
    [
        (-1, SKIPPED, "previewed"),
        (0, [], "previewed"),
        (0, SKIPPED, "applied"),
        (1, {}, "previewed"),
    ],
)
def test_database_rejects_invalid_zero_batches_or_nonarray_report(
    postgres_database, users, rows, skipped, status
):
    with pytest.raises(DBAPIError), postgres_database.sessions.begin() as database:
        database.add(
            ImportBatch(
                file_name="invalid.xlsx",
                file_sha256="c" * 64,
                adapter_version="project-ledger-v2",
                rows=rows,
                skipped_rows=skipped,
                summary=[],
                status=status,
                created_by=users["admin"].id,
            )
        )
        database.flush()
    with postgres_database.sessions() as database:
        assert database.scalar(select(ImportBatch.id)) is None
