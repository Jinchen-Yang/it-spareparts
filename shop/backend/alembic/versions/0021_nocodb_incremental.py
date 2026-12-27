"""有界资料筛选函数及核心事务内的 NocoDB dirty 队列。"""

import sys
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = "0021_nocodb_incremental"
down_revision = "0020_manual_research"
branch_labels = None
depends_on = None


def _unicode_ranges(predicate, start=0):
    """将执行迁移的Python Unicode表固化到SQL，避免PG locale决定字符分类。"""
    ranges = []
    first = last = None
    for code in range(start, sys.maxunicode + 1):
        if predicate(chr(code)):
            if first is None:
                first = last = code
            elif code == last + 1:
                last = code
            else:
                ranges.append(chr(first) if first == last else f"{chr(first)}-{chr(last)}")
                first = last = code
    if first is not None:
        ranges.append(chr(first) if first == last else f"{chr(first)}-{chr(last)}")
    return "[" + "".join(ranges) + "]"


def upgrade():
    # 本revision尚未上线；统一修订，锁争用时回滚整个迁移，不无限等待生产写事务。
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute('CREATE INDEX ix_pn_norm_c_id ON pn (pn_norm COLLATE "C", id)')
    op.create_table(
        "nocodb_projection_dirty",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error_code", sa.String(64)),
        sa.Column("last_failed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint("kind IN ('pn','row')", name="kind"),
    )
    op.create_index(
        "ix_nocodb_projection_dirty_entity", "nocodb_projection_dirty", ["kind", "entity_id", "id"]
    )
    op.create_table(
        "nocodb_projection_dead_letter",
        sa.Column("event_id", sa.BigInteger(), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "failed_at",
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
    # Python re.I对ASCII另接受İıſK；casefold键名还支持ﬅ/ﬆ等ASCII展开。
    op.execute("""CREATE FUNCTION catalog_ascii_fold(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT translate(value,
        'ABCDEFGHIJKLMNOPQRSTUVWXYZİıſK', 'abcdefghijklmnopqrstuvwxyziisk') $$""")
    casefold_expression = (
        "translate(value, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
    )
    for code in range(128, sys.maxunicode + 1):
        character = chr(code)
        folded = character.casefold()
        if folded.isascii():
            casefold_expression = f"replace({casefold_expression}, '{character}', '{folded}')"
    op.execute(f"""CREATE FUNCTION catalog_ascii_casefold(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT {casefold_expression} $$""")
    op.execute("""CREATE FUNCTION catalog_spec_key(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT regexp_replace(
        catalog_ascii_casefold(catalog_space(value)), '[ _-]+', '', 'g') $$""")
    # Python词字符是Unicode alnum与_，包括PG locale可能不识别的²等数字。
    # 英文词边界前先把这些非ASCII词字符映成_，保留ASCII单词并明确使用C排序规则。
    word_characters = _unicode_ranges(str.isalnum, 128)
    op.execute(rf"""CREATE FUNCTION catalog_word_text(value text) RETURNS text
      LANGUAGE sql IMMUTABLE AS $$ SELECT CASE
        WHEN catalog_ascii_fold(value) COLLATE "C" !~ '[a-z]'
          OR catalog_ascii_fold(value) COLLATE "C" !~ '[^\x01-\x7f]'
        THEN catalog_ascii_fold(value)
        ELSE regexp_replace(catalog_ascii_fold(value) COLLATE "C",
          '{word_characters}', '_', 'g') END $$""")
    op.execute(
        "COMMENT ON FUNCTION catalog_word_text(text) IS "
        f"'Python Unicode {unicodedata.unidata_version}; Python升级需重新验证并替换Unicode函数'"
    )
    op.execute("""CREATE FUNCTION catalog_value_present(value jsonb) RETURNS boolean
      LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN
        IF jsonb_typeof(value) = 'object' THEN RETURN catalog_value_present(value->'value'); END IF;
        RETURN coalesce(jsonb_typeof(value) NOT IN ('boolean','array','null') AND
          catalog_ascii_fold(catalog_trim(value #>> '{}')) NOT IN
            ('','-','--','未知','待填','待确认','unknown','n/a','null','none'),false);
      END $$""")
    # 只替换\d，保留原核数ASCII首位[1-9]和小数尾的字面ASCII 0。
    decimal_characters = _unicode_ranges(str.isdecimal)
    op.execute(
        r"""CREATE FUNCTION catalog_parameter_valid(label text, value jsonb) RETURNS boolean
      LANGUAGE plpgsql IMMUTABLE AS $$ DECLARE v text; amount text[]; BEGIN
        IF NOT catalog_value_present(value) THEN RETURN false; END IF;
        v := CASE WHEN jsonb_typeof(value)='object' THEN
          catalog_trim(coalesce(value->>'value','') || ' ' || CASE
            WHEN value->'unit' IS NULL OR value->'unit' IN
              ('null'::jsonb,'false'::jsonb,'0'::jsonb,'""'::jsonb,'[]'::jsonb,'{}'::jsonb)
            THEN '' ELSE value->>'unit' END)
          ELSE catalog_trim(value #>> '{}') END;
        v := catalog_ascii_fold(v);
        IF label='核数' THEN RETURN v COLLATE "C" ~
          '^[1-9]\d*(\.0+)? *(核(心)?|cores?)?$'; END IF;
        IF label='容量' THEN
          amount := regexp_match(v COLLATE "C",'^(\d+(\.\d+)?) *([kmgtpe]i?b|兆|吉字节|太字节)$');
          RETURN amount IS NOT NULL AND translate(amount[1], '__DIGITS__', '__VALUES__') ~ '[1-9]';
        END IF;
        IF label='内存代际' THEN RETURN catalog_word_text(v) COLLATE "C" ~
          '(^|[^a-z0-9_])(lp)?ddr[2-6]($|[^a-z0-9_])'; END IF;
        IF label='频率' THEN RETURN v COLLATE "C" ~ '\d+(\.\d+)? *([gmk]hz|mt/s|mts|兆赫)'; END IF;
        IF label='尺寸' THEN RETURN v COLLATE "C" ~ '\d+(\.\d+)? *(英寸|inch(es)?|["″])'
          OR catalog_word_text(v) COLLATE "C" ~
            '(^|[^a-z0-9_])(m\.2|u\.2|sff|lff)($|[^a-z0-9_])'; END IF;
        RETURN true;
      END $$""".replace(r"\d", decimal_characters)
        .replace(
            "__DIGITS__",
            "".join(chr(code) for code in range(sys.maxunicode + 1) if chr(code).isdecimal()),
        )
        .replace(
            "__VALUES__",
            "".join(
                str(unicodedata.decimal(chr(code)))
                for code in range(sys.maxunicode + 1)
                if chr(code).isdecimal()
            ),
        )
    )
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
    op.execute("SET LOCAL lock_timeout='3s'")
    # 有业务事务即拒绝降级，避免逐表等待与业务的不同写表顺序形成死锁。
    # 获锁后阻止检查空队列与DROP之间再追加事件；拒绝时整个迁移回滚。
    op.execute(
        "LOCK TABLE pn, sku, image, import_row, import_batch, nocodb_row_state "
        "IN SHARE ROW EXCLUSIVE MODE NOWAIT"
    )
    op.execute(
        "LOCK TABLE nocodb_projection_dirty, nocodb_projection_dead_letter IN ACCESS EXCLUSIVE MODE"
    )
    # 队列可由快照重建，但不能静默丢弃尚未投影的核心业务修改。
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM nocodb_projection_dirty)")):
        raise RuntimeError("仍有待投影修改，先排空队列或使用兼容代码回退，不能破坏性降级")
    if connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM nocodb_projection_dead_letter)")):
        raise RuntimeError("仍有投影失败审计，保留死信并使用兼容代码回退，不能破坏性降级")
    for table in ("pn", "sku", "image", "import_row", "import_batch", "nocodb_row_state"):
        op.execute(f"DROP TRIGGER nocodb_dirty ON {table}")
    op.execute("DROP FUNCTION nocodb_capture_dirty()")
    op.execute("DROP FUNCTION nocodb_mark_dirty(text,uuid)")
    op.execute("DROP FUNCTION catalog_parameter_valid(text,jsonb)")
    op.execute("DROP FUNCTION catalog_value_present(jsonb)")
    op.execute("DROP FUNCTION catalog_word_text(text)")
    op.execute("DROP FUNCTION catalog_spec_key(text)")
    op.execute("DROP FUNCTION catalog_ascii_casefold(text)")
    op.execute("DROP FUNCTION catalog_ascii_fold(text)")
    op.execute("DROP FUNCTION catalog_trim(text)")
    op.execute("DROP FUNCTION catalog_space(text)")
    op.drop_table("nocodb_projection_dirty")
    op.drop_table("nocodb_projection_dead_letter")
    op.drop_index("ix_pn_norm_c_id", table_name="pn")
