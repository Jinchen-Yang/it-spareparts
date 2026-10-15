"""有界资料筛选函数及核心事务内的 NocoDB dirty 队列。"""

import sqlalchemy as sa
from alembic import op

revision = "0021_nocodb_incremental"
down_revision = "0020_manual_research"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nocodb_projection_dirty",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint("kind IN ('pn','row')", name="kind"),
    )
    # 与Python str.strip/\s相同的29个Unicode空白，内部也归一以供参数/键名校验。
    op.execute(r"""CREATE FUNCTION catalog_space(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT translate(value,
        U&'\0009\000a\000b\000c\000d\001c\001d\001e\001f\0020\0085\00a0\1680' ||
        U&'\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200a' ||
        U&'\2028\2029\202f\205f\3000', repeat(' ',29)) $$""")
    op.execute("""CREATE FUNCTION catalog_trim(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT btrim(catalog_space(value)) $$""")
    op.execute("""CREATE FUNCTION catalog_value_present(value jsonb) RETURNS boolean
      LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN
        IF jsonb_typeof(value) = 'object' THEN RETURN catalog_value_present(value->'value'); END IF;
        RETURN coalesce(jsonb_typeof(value) NOT IN ('boolean','array','null') AND
          lower(catalog_trim(value #>> '{}')) NOT IN
            ('','-','--','未知','待填','待确认','unknown','n/a','null','none'),false);
      END $$""")
    op.execute(r"""CREATE FUNCTION catalog_parameter_valid(label text, value jsonb) RETURNS boolean
      LANGUAGE plpgsql IMMUTABLE AS $$ DECLARE v text; amount text[]; BEGIN
        IF NOT catalog_value_present(value) THEN RETURN false; END IF;
        v := CASE WHEN jsonb_typeof(value)='object' THEN
          catalog_trim(coalesce(value->>'value','') || ' ' || coalesce(value->>'unit',''))
          ELSE catalog_trim(value #>> '{}') END;
        IF label='核数' THEN RETURN v ~* '^[1-9]\d*(\.0+)?\s*(核(心)?|cores?)?$'; END IF;
        IF label='容量' THEN
          amount := regexp_match(v,'^(\d+(\.\d+)?)\s*([KMGTPE]i?B|兆|吉字节|太字节)$','i');
          RETURN amount IS NOT NULL AND amount[1] ~ '[1-9]';
        END IF;
        IF label='内存代际' THEN RETURN v ~* '\m(LP)?DDR[2-6]\M'; END IF;
        IF label='频率' THEN RETURN v ~* '\d+(\.\d+)?\s*([GMK]HZ|MT/S|MTS|兆赫)'; END IF;
        IF label='尺寸' THEN RETURN v ~*
          '\d+(\.\d+)?\s*(英寸|inch(es)?|["″])|\m(M\.2|U\.2|SFF|LFF)\M'; END IF;
        RETURN true;
      END $$""")
    op.execute("""CREATE FUNCTION nocodb_mark_dirty(k text, identity uuid) RETURNS void
      LANGUAGE plpgsql AS $$ BEGIN
        IF identity IS NULL THEN RETURN; END IF;
        INSERT INTO nocodb_projection_dirty(kind,entity_id) VALUES(k,identity);
      END $$""")
    op.execute("""CREATE FUNCTION nocodb_capture_dirty() RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE prior jsonb; current jsonb; r record; BEGIN
        IF TG_OP<>'INSERT' THEN prior:=to_jsonb(OLD); END IF;
        IF TG_OP<>'DELETE' THEN current:=to_jsonb(NEW); END IF;
        IF TG_TABLE_NAME='pn' THEN
          IF TG_OP<>'UPDATE' OR
            ROW(OLD.pn_display,OLD.pn_norm,OLD.catalog_active,OLD.merged_into_id)
            IS DISTINCT FROM
            ROW(NEW.pn_display,NEW.pn_norm,NEW.catalog_active,NEW.merged_into_id) THEN
            PERFORM nocodb_mark_dirty('pn',(coalesce(current,prior)->>'id')::uuid);
          END IF;
        ELSIF TG_TABLE_NAME IN ('sku','image') THEN
          IF TG_OP<>'INSERT' THEN PERFORM nocodb_mark_dirty('pn',(prior->>'pn_id')::uuid); END IF;
          IF TG_OP<>'DELETE' AND (prior->>'pn_id') IS DISTINCT FROM current->>'pn_id' THEN
            PERFORM nocodb_mark_dirty('pn',(current->>'pn_id')::uuid);
          END IF;
        ELSIF TG_TABLE_NAME='import_row' THEN
          FOR r IN SELECT DISTINCT ar.id FROM workbook_archive_row ar
            JOIN workbook_archive a ON a.id=ar.archive_id
            JOIN nocodb_row_state ns ON ns.row_id=ar.id
            WHERE (a.batch_id=(prior->>'batch_id')::uuid
              AND ar.sheet_name=prior->>'source_sheet'
              AND ar.row_number=(prior->>'row_number')::int)
               OR (a.batch_id=(current->>'batch_id')::uuid
              AND ar.sheet_name=current->>'source_sheet'
              AND ar.row_number=(current->>'row_number')::int)
          LOOP PERFORM nocodb_mark_dirty('row',r.id); END LOOP;
        ELSIF TG_TABLE_NAME='import_batch' THEN
          IF TG_OP='UPDATE' AND OLD.status IS DISTINCT FROM NEW.status THEN
            FOR r IN SELECT ar.id FROM workbook_archive_row ar
              JOIN workbook_archive a ON a.id=ar.archive_id
              JOIN nocodb_row_state ns ON ns.row_id=ar.id WHERE a.batch_id=NEW.id
            LOOP PERFORM nocodb_mark_dirty('row',r.id); END LOOP;
          END IF;
        ELSE
          PERFORM nocodb_mark_dirty('row',(coalesce(current,prior)->>'row_id')::uuid);
        END IF;
        RETURN NULL;
      END $$""")
    for table in ("pn", "sku", "image", "import_row", "import_batch", "nocodb_row_state"):
        op.execute(
            f"CREATE TRIGGER nocodb_dirty AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION nocodb_capture_dirty()"
        )
    # 一次性种子仍走有界消费者；只投影显式 bootstrap 的工作簿，不发布其他档案。
    op.execute("INSERT INTO nocodb_projection_dirty(kind,entity_id) SELECT 'pn',id FROM pn")
    op.execute(
        "INSERT INTO nocodb_projection_dirty(kind,entity_id) "
        "SELECT 'row',row_id FROM nocodb_row_state"
    )


def downgrade():
    # 队列可由快照重建，但不能静默丢弃尚未投影的核心业务修改。
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM nocodb_projection_dirty)")):
        raise RuntimeError("仍有待投影修改，先排空队列或使用兼容代码回退，不能破坏性降级")
    for table in ("pn", "sku", "image", "import_row", "import_batch", "nocodb_row_state"):
        op.execute(f"DROP TRIGGER nocodb_dirty ON {table}")
    op.execute("DROP FUNCTION nocodb_capture_dirty()")
    op.execute("DROP FUNCTION nocodb_mark_dirty(text,uuid)")
    op.execute("DROP FUNCTION catalog_parameter_valid(text,jsonb)")
    op.execute("DROP FUNCTION catalog_value_present(jsonb)")
    op.execute("DROP FUNCTION catalog_trim(text)")
    op.execute("DROP FUNCTION catalog_space(text)")
    op.drop_table("nocodb_projection_dirty")
