"""迁移链完整性：离线 SQL 可渲染、单一 head、目录导入表可往返。"""

from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.catalog_import_models import CatalogImportConflict, CatalogImportState, CatalogPartLink
from app.models import PN, now_utc

ALEMBIC_CONFIG = Path(__file__).resolve().parents[1] / "alembic.ini"
CURRENT_HEAD = "0042_xgj_multi_shop_listings"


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
        "xianguanjia_authorization",
        "xianguanjia_category",
        "pn_listing_category",
        "xgj_publish_job",
        "warehouse_binding",
        "warehouse_sku",
        "warehouse_offer",
        "xgj_listing_batch",
    ):
        assert f"CREATE TABLE {table}" in sql
    assert "schema_version" in sql
    assert "ck_cycle_sell_delivery_schema_version" in sql
    assert "qty BETWEEN 1 AND 1000" in sql
    assert "ck_cycle_sell_listing_reserved" in sql
    assert "ck_cycle_sell_open_shop_required" in sql
    assert "uq_cycle_sell_open_sku_shop" in sql
    assert "uq_cycle_sell_open_external_id" in sql
    assert "is_pro" in sql
    assert "ck_xgj_authorization_status" in sql
    assert "ck_pn_listing_category_source" in sql
    assert "ck_xgj_publish_job_confirm_required" in sql


def test_migration_chain_has_a_single_head():
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_heads()
    assert heads == [CURRENT_HEAD]
    watermarks = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_revision(
        "0035_catalog_watermarks"
    )
    assert watermarks is not None and watermarks.down_revision == "0034_xgj_open_inventory"
    revision = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_revision(
        "0031_xgj_publish_job"
    )
    assert revision is not None and revision.down_revision == "0030_xgj_listing_groundwork"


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


@pytest.mark.postgres
def test_cycle_sell_qty_upgrade_keeps_stock_and_downgrade_stops_above_one(postgres_database, users):
    """升级只加 schema_version，不改在手；已有 qty>1 时降级失败且不删流水。"""
    from app.cycle_sell_models import CycleSellDelivery
    from app.inventory_models import StockTxn
    from app.models import SKU

    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="QTY-MIG",
            pn_display="QTY-MIG",
            created_by=users["admin"].id,
            catalog_active=True,
        )
        sku = SKU(grade="good", qty_on_hand=7)
        pn.skus = [sku]
        session.add(pn)
        session.flush()
        session.add(
            StockTxn(
                sku_id=sku.id,
                kind="in",
                qty=7,
                balance_after=7,
                reason="迁移前入库",
                operator_id=users["admin"].id,
                external_reference="migration-before-0029",
                origin={"source": "测试"},
            )
        )
        session.add(
            CycleSellDelivery(
                delivery_id=uuid4(),
                unit_id=1,
                part_id=101,
                condition_bucket="good",
                qty=1,
                schema_version=1,
                stock_applied=False,
                status="blocked",
                created_at=now_utc(),
            )
        )

    def column_names(connection):
        return {
            column["name"]
            for column in inspect(connection).get_columns(
                "cycle_sell_delivery", schema=postgres_database.test_schema
            )
        }

    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0028_cycle_sell")
        connection.commit()
        assert "schema_version" not in column_names(connection)
        assert connection.scalar(text("SELECT qty FROM cycle_sell_delivery")) == 1
        assert connection.scalar(text("SELECT qty_on_hand FROM sku")) == 7
        assert connection.scalar(text("SELECT count(*) FROM stock_txn")) == 1
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        connection.commit()
        assert "schema_version" in column_names(connection)
        assert connection.scalar(text("SELECT schema_version FROM cycle_sell_delivery")) == 1
        assert connection.scalar(text("SELECT qty FROM cycle_sell_delivery")) == 1
        assert connection.scalar(text("SELECT qty_on_hand FROM sku")) == 7
        assert connection.scalar(text("SELECT count(*) FROM stock_txn")) == 1
        connection.execute(text("UPDATE cycle_sell_delivery SET qty = 4"))
        connection.commit()
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        with pytest.raises(IntegrityError):
            command.downgrade(config, "0028_cycle_sell")
        connection.rollback()
        assert connection.scalar(text("SELECT qty FROM cycle_sell_delivery")) == 4
        assert connection.scalar(text("SELECT schema_version FROM cycle_sell_delivery")) == 1
        assert connection.scalar(text("SELECT qty_on_hand FROM sku")) == 7
        assert connection.scalar(text("SELECT count(*) FROM stock_txn")) == 1
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == CURRENT_HEAD


@pytest.mark.postgres
def test_open_api_upgrade_preserves_existing_category_mapping(postgres_database, users):
    with postgres_database.sessions.begin() as session:
        pn = PN(pn_norm="MIGRATION-XGJ", pn_display="MIGRATION-XGJ", created_by=users["admin"].id)
        session.add(pn)
        session.flush()
        pn_id = pn.id

    config = Config(str(ALEMBIC_CONFIG))
    with postgres_database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0032_xgj_publish_action")
        connection.execute(
            text("""
            INSERT INTO xianguanjia_category (category_id, channel_cat_id, name, raw, synced_at)
            VALUES (50025387, 'existing-leaf', '旧类目', '{}', now())
        """)
        )
        connection.execute(
            text("""
            INSERT INTO pn_listing_category (pn_id, category_id, created_at, updated_at)
            VALUES (:pn_id, 50025387, now(), now())
        """),
            {"pn_id": pn_id},
        )
        command.upgrade(config, "head")
        row = connection.execute(
            text("""
            SELECT category_id, channel_cat_id FROM pn_listing_category WHERE pn_id = :pn_id
        """),
            {"pn_id": pn_id},
        ).one()
        assert tuple(row) == (50025387, "existing-leaf")


@pytest.mark.postgres
def test_existing_order_keeps_single_shop_receipt_keys(postgres_database):
    config = Config(str(ALEMBIC_CONFIG))
    insert_order = text("""
        INSERT INTO xgj_stock_order
         (shop, order_no, notice_time, notice_status, notice_refund,
          stock_status, sync_status, shortage, attempts, wake_at, updated_at)
        VALUES (:shop,'100',10,12,0,'reserved','pending',false,0,now(),now())
    """)
    with postgres_database.engine.connect() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "0040_shop_stock")
        conn.execute(insert_order, {"shop": "A"})
        conn.commit()
        command.upgrade(config, "head")
        conn.execute(insert_order, {"shop": "B"})
        assert conn.execute(
            text("""
            SELECT shop, legacy_receipt_key, unit_price_cents FROM xgj_stock_order ORDER BY shop
        """)
        ).all() == [("A", True, None), ("B", False, None)]
        conn.commit()
        from sqlalchemy.exc import DBAPIError

        with pytest.raises(DBAPIError, match="暂停降级"):
            command.downgrade(config, "0040_shop_stock")
        conn.rollback()
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == CURRENT_HEAD
