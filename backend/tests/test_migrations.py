"""迁移链完整性：离线 SQL 可渲染、单一 head、目录导入表可往返。"""

from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select

from app.catalog_import_models import CatalogImportConflict, CatalogImportState, CatalogPartLink
from app.models import PN, now_utc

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
        "catalog_part_link",
        "catalog_import_conflict",
        "catalog_import_state",
        "catalog_import_run",
        "integration_request_log",
        "pn_master_sync_state",
        "pn_master_merge_conflict",
        "catalog_delivery_receipt",
        "cycle_sell_setting",
        "cycle_sell_delivery",
        "cycle_sell_listing",
    ):
        assert f"CREATE TABLE {table}" in sql


def test_migration_chain_has_a_single_head():
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_heads()
    assert heads == ["0028_cycle_sell"]


@pytest.mark.postgres
def test_catalog_import_tables_round_trip_and_keep_business_rows(postgres_database, users):
    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="MIGRATION-IMPORT",
            pn_display="MIGRATION-IMPORT",
            created_by=users["admin"].id,
        )
        session.add(pn)
        session.flush()
        session.add(
            CatalogPartLink(
                source_namespace="itsp",
                part_id=7,
                pn_id=pn.id,
                pn_std="MIGRATION-IMPORT",
                status="active",
                upstream_updated_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
        session.add(
            CatalogImportConflict(
                source_namespace="itsp",
                part_id=8,
                kind="invalid_item",
                first_seen_at=now_utc(),
                last_seen_at=now_utc(),
            )
        )
        state = CatalogImportState(
            source_namespace="itsp",
            cursor="cursor-sample",
            updated_at=now_utc(),
            full_pass_started_at=now_utc(),
        )
        session.add(state)
    # 降级到 0022 只删导入四表（不动采购价授权列）；导入写出的 PN/SKU 是普通业务行，必须保留。
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0022_purchase_price_grant")
        connection.commit()
    with postgres_database.sessions() as session:
        names = set(inspect(session.bind).get_table_names())
        assert "pn" in names
        assert not any(
            table in names
            for table in (
                "catalog_part_link",
                "catalog_import_conflict",
                "catalog_import_state",
                "catalog_import_run",
            )
        )
        kept = session.scalar(select(PN).where(PN.pn_norm == "MIGRATION-IMPORT"))
        assert kept is not None and kept.catalog_active
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        connection.commit()
    with postgres_database.sessions() as session:
        names = set(inspect(session.bind).get_table_names())
        assert {
            "catalog_part_link",
            "catalog_import_conflict",
            "catalog_import_state",
            "catalog_import_run",
        } <= names
        # 表重建后映射数据不保留；业务行仍在。
        links = session.scalars(select(CatalogPartLink)).all()
        assert links == []
        kept = session.scalar(select(PN).where(PN.pn_norm == "MIGRATION-IMPORT"))
        assert kept is not None


@pytest.mark.postgres
def test_pn_master_sync_state_round_trip(postgres_database):
    """0025 只新增单行水位表；降级删表、再升级后结构与约束恢复。"""
    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0024_gallery_integration")
        connection.commit()
        names = set(inspect(connection).get_table_names(schema=postgres_database.test_schema))
        assert "pn_master_sync_state" not in names
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        connection.commit()
        names = set(inspect(connection).get_table_names(schema=postgres_database.test_schema))
        assert "pn_master_sync_state" in names
        columns = {
            column["name"]
            for column in inspect(connection).get_columns(
                "pn_master_sync_state", schema=postgres_database.test_schema
            )
        }
        assert columns == {"id", "cursor", "cursor_updated_at", "last_run_at", "last_error"}
