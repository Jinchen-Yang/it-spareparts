"""独立 PostgreSQL 投影。NocoDB 只获原格列 UPDATE，其余字段由桥接维护。"""

import re

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    create_engine,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import make_url

SCHEMA = "shop_projection"


def projection_engine(url, core_url):
    """拒绝误将核心库当投影库；不输出含密码的 DSN。"""
    parsed, core = make_url(url), make_url(core_url)
    if parsed.drivername != "postgresql+psycopg" or not parsed.database:
        raise ValueError("投影库必须是独立 PostgreSQL 数据库")
    if parsed.database == core.database:
        raise ValueError("投影库名称不能与 Shop 核心库相同")
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=15000 -c lock_timeout=3000",
        },
    )


def tables(table_name=None, columns=(), *, schema=SCHEMA):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise ValueError("无效投影 schema")
    metadata = MetaData(schema=schema)
    stock = Table(
        "pn_stock",
        metadata,
        Column("pn_id", Uuid, primary_key=True),
        Column("pn", Text, nullable=False),
        Column("good_units", Integer, nullable=False, server_default="0"),
        Column("bad_units", Integer, nullable=False, server_default="0"),
        Column("shop_good_qty", Integer, nullable=False, server_default="0"),
        Column("shop_bad_qty", Integer, nullable=False, server_default="0"),
        Column("adjustment_good_qty", Integer, nullable=False, server_default="0"),
        Column("adjustment_bad_qty", Integer, nullable=False, server_default="0"),
        Column("sync_status", Text, nullable=False, server_default="synced"),
        Column("attachments", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
        Column("original_url", Text),
        Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )
    sheet = None
    if table_name is not None:
        if not re.fullmatch(r"sheet_[0-9a-f]{32}", table_name):
            raise ValueError("无效投影表名")
        fields = [int(item["column"]) for item in columns]
        if not fields or len(fields) != len(set(fields)) or min(fields) < 1 or max(fields) > 64:
            raise ValueError("无效原始列映射")
        sheet = Table(
            table_name,
            metadata,
            Column("row_id", Uuid, primary_key=True),
            Column("source_row_number", Integer, nullable=False),
            *(Column(f"c{number:02}", Text) for number in fields),
            Column("draft_version", BigInteger, nullable=False, server_default="0"),
            Column("processed_version", BigInteger, nullable=False, server_default="-1"),
            Column(
                "draft_updated_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=text("now()"),
            ),
            Column("synced_pn_id", Uuid, ForeignKey(stock.c.pn_id)),
            Column("good_unit", Integer, nullable=False, server_default="0"),
            Column("bad_unit", Integer, nullable=False, server_default="0"),
            Column("sync_status", Text, nullable=False, server_default="pending"),
            Column("sync_error", Text),
            Column("synced_at", DateTime(timezone=True)),
            CheckConstraint("good_unit IN (0,1) AND bad_unit IN (0,1) AND good_unit+bad_unit<=1"),
            CheckConstraint("good_unit+bad_unit=0 OR synced_pn_id IS NOT NULL"),
        )
        Index(f"ix_{table_name}_synced_pn", sheet.c.synced_pn_id)
    return metadata, stock, sheet


def initialize(connection, table_name, columns, *, schema=SCHEMA):
    metadata, _, sheet = tables(table_name, columns, schema=schema)
    connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    metadata.create_all(connection)
    # 既有显式映射表也补关联索引，不改原格或草稿。
    for index in sheet.indexes:
        index.create(connection, checkfirst=True)
    # UPDATE 的列级权限由 PostgreSQL 检查；触发器赋值只维护受保护 NEW 系统字段。
    names = [f"c{int(item['column']):02}" for item in columns]
    old, new = (", ".join(f'{prefix}."{name}"' for name in names) for prefix in ("OLD", "NEW"))
    function = f"version_{table_name[6:]}"
    connection.execute(
        text(f'''CREATE OR REPLACE FUNCTION "{schema}"."{function}"()
        RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
          IF ROW({old}) IS DISTINCT FROM ROW({new}) THEN
            NEW.draft_version := OLD.draft_version + 1;
            NEW.draft_updated_at := clock_timestamp();
            NEW.sync_status := 'pending';
            NEW.sync_error := NULL;
          END IF;
          RETURN NEW;
        END $$''')
    )
    connection.execute(text(f'DROP TRIGGER IF EXISTS draft_changed ON "{schema}"."{table_name}"'))
    connection.execute(
        text(f'''CREATE TRIGGER draft_changed BEFORE UPDATE ON "{schema}"."{table_name}"
        FOR EACH ROW EXECUTE FUNCTION "{schema}"."{function}"()''')
    )
    return sheet


def grant_editor(connection, role, sheets, *, schema=SCHEMA):
    """由部署 bootstrap 明确调用；不授予 INSERT/DELETE/DDL 或系统字段更新。"""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", role):
        raise ValueError("无效 editor 角色")
    _, stock, _ = tables(schema=schema)
    trusted_role = connection.execute(
        text(
            "SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls) "
            "AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=pg_roles.oid) "
            "FROM pg_roles WHERE rolname=:role"
        ),
        {"role": role},
    ).scalar()
    if not trusted_role:
        raise ValueError("editor 必须为独立无管理权限且不属于其他角色的账号")
    connection.execute(text(f'REVOKE CREATE ON SCHEMA "{schema}" FROM "{role}"'))
    connection.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
    targets = [(stock, [])] + [
        (tables(mapping.table_name, mapping.columns, schema=schema)[2], mapping.columns)
        for mapping in sheets
    ]
    for sheet, columns in targets:
        fullname = f'"{schema}"."{sheet.name}"'
        # 角色必须为本集成专属。清除旧的表级 grant，列级 grant 也按现有表全部清除。
        connection.execute(text(f'REVOKE ALL ON {fullname} FROM "{role}"'))
        actual_columns = list(
            connection.scalars(
                text(
                    "SELECT attname FROM pg_attribute WHERE attrelid=CAST(:table AS regclass) "
                    "AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
                ),
                {"table": fullname},
            )
        )
        quote = connection.dialect.identifier_preparer.quote_identifier
        fields = ",".join(quote(name) for name in actual_columns)
        connection.execute(
            text(
                f"REVOKE UPDATE ({fields}), INSERT ({fields}), REFERENCES ({fields}) "
                f'ON {fullname} FROM "{role}"'
            )
        )
        connection.execute(text(f'GRANT SELECT ON {fullname} TO "{role}"'))
        if columns:
            fields = ",".join(f'"c{int(item["column"]):02}"' for item in columns)
            connection.execute(text(f'GRANT UPDATE ({fields}) ON {fullname} TO "{role}"'))
        # 拒绝所有权、PUBLIC 或继承角色绕过列限制；不擅自改其他角色权限。
        protected = [
            name
            for name in actual_columns
            if name not in {f"c{int(item['column']):02}" for item in columns}
        ]
        unsafe = connection.scalar(
            text(
                "SELECT has_schema_privilege(:role,:schema,'CREATE') OR "
                "has_table_privilege(:role,:table,'INSERT,DELETE,TRUNCATE,TRIGGER,REFERENCES') OR "
                "EXISTS (SELECT 1 FROM unnest(CAST(:columns AS text[])) c "
                "WHERE has_column_privilege(:role,:table,c,'UPDATE,INSERT,REFERENCES'))"
            ),
            {"role": role, "schema": schema, "table": fullname, "columns": protected},
        )
        if unsafe:
            raise ValueError("editor 仍可修改保护列或表结构，请使用独立受限角色")


def grant_mapped_editor(sessions, engine, role, *, schema=SCHEMA):
    """显式部署入口：只授权核心映射登记过的投影，在一个投影事务内重设和核验。"""
    from app.nocodb_bridge_models import NocoSheet

    with sessions() as session:
        sheets = session.scalars(select(NocoSheet).order_by(NocoSheet.id)).all()
    if not sheets:
        raise ValueError("尚无已初始化的工作簿投影，请先运行--bootstrap")
    with engine.begin() as connection:
        grant_editor(connection, role, sheets, schema=schema)
    return {
        "action": "grant_editor",
        "role": role,
        "sheet_count": len(sheets),
        "editable_column_count": sum(len(sheet.columns) for sheet in sheets),
        "stock_read_only": True,
        "system_columns_read_only": True,
    }
