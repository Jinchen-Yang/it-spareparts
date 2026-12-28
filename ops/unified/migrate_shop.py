"""D-0085。只在本机停写的 PostgreSQL 15 演练副本间导入商城。见 migration.md。"""

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

HEAD = "0042_xgj_multi_shop_listings"
SEED = "catalog_queue_state"
# 0042 的全量清单（表结构与 0041 一致）。即使两份副本恰好缺失同一张表也不能出具成功报告。
TABLES = frozenset("""
    users auth_session pn sku audit_log image agent_job upload_session upload_intent
    bundle_request agent_run import_batch import_row stock_txn pn_merge pn_merge_reservation
    workbook_archive workbook_archive_row resumable_upload cloud_service_state ai_image_recovery
    workbook_collaboration workbook_edit workbook_cell_override nocodb_sheet nocodb_row_state
    image_inbox inbox_job catalog_task catalog_field_audit catalog_queue_state
    manual_research_request
    nocodb_projection_dirty nocodb_projection_dead_letter catalog_part_link catalog_import_conflict
    catalog_import_state catalog_import_run integration_request_log pn_master_sync_state
    pn_master_merge_conflict catalog_delivery_receipt cycle_sell_setting cycle_sell_delivery
    cycle_sell_listing xianguanjia_authorization xianguanjia_category pn_listing_category
    xgj_publish_job warehouse_binding warehouse_sku warehouse_offer xgj_listing_batch
    xgj_stock_order xgj_order_cursor warehouse_position warehouse_reservation warehouse_receipt
    warehouse_movement
""".split())
ID = sql.Identifier
SQL = sql.SQL


class Refused(Exception):
    """仅包含诊断信息，避免原始 SQL 异常、连接串和行内容进入报告。"""


def connection_args(dsn):
    try:
        args = conninfo_to_dict(dsn.replace("postgresql+psycopg://", "postgresql://", 1))
    except psycopg.Error:
        raise Refused("连接串格式错误") from None
    if set(args) - {"host", "port", "user", "password", "dbname", "sslmode"}:
        raise Refused("连接串包含额外选项")
    host = args.get("host", "")
    if host in ("127.0.0.1", "::1", "localhost"):
        args["hostaddr"] = "::1" if host == "::1" else "127.0.0.1"
    elif not (host.startswith("/") and "," not in host):
        raise Refused("只接受显式本机地址或本机 Unix socket")
    name = args.get("dbname", "")
    parts = set(re.split("[-_]", name.lower()))
    if (not re.fullmatch("[a-zA-Z0-9_-]{1,63}", name)
            or not parts.intersection({"test", "drill", "dev", "sandbox", "rehearsal"})
            or parts.intersection({"prod", "production", "live"})):
        raise Refused("仅限带独立演练标记的非生产库名")
    return args


def connect(args, *, readonly):
    options = "-c row_security=off -c lock_timeout=5s -c search_path=pg_catalog"
    if readonly:
        options += " -c default_transaction_read_only=on"
    return psycopg.connect(**args, options=options, connect_timeout=5,
                           application_name="shop_import_drill", prepare_threshold=None)


def setup(db, schema, expected, readonly):
    if readonly:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    name, oid, port, local, ro, enc = db.execute("""
        SELECT datname, oid, current_setting('port'),
               inet_server_addr() IS NULL OR inet_server_addr() IN ('127.0.0.1','::1'),
               current_setting('transaction_read_only'), pg_encoding_to_char(encoding)
        FROM pg_database WHERE datname=current_database()
    """).fetchone()
    if name != expected or not local or db.info.server_version // 10000 != 15 or enc != "UTF8":
        raise Refused("需要显式指定的本机 PostgreSQL 15 UTF8 副本")
    if readonly and ro != "on":
        raise Refused("未进入只读事务")
    if schema == "shop":
        db.execute("SET LOCAL ROLE shop_owner")
        if not db.execute("""
            SELECT EXISTS (SELECT FROM pg_namespace
                           WHERE nspname='shop' AND nspowner='shop_owner'::regrole)
               AND EXISTS (SELECT FROM pg_namespace
                           WHERE nspname='public' AND nspowner='itsp_owner'::regrole)
               AND EXISTS (SELECT FROM pg_namespace
                           WHERE nspname='unified' AND nspowner='unified_owner'::regrole)
               AND to_regclass('public.alembic_version') IS NOT NULL
        """).fetchone()[0]:
            raise Refused("目标库没有一体化主站或 schema 属主不符")
    db.execute(SQL("SET LOCAL search_path TO {}").format(ID(schema)))
    if db.execute("SELECT current_schema()").fetchone()[0] != schema:
        raise Refused("schema 不可见")
    if db.execute("SELECT version_num FROM alembic_version").fetchall() != [(HEAD,)]:
        raise Refused(f"{schema} 必须恰好位于商城迁移头 {HEAD}")
    return [name, oid, port]


@dataclass
class Layout:
    keys: dict
    columns: list
    constraints: list
    indexes: list
    triggers: list
    sequences: list


def inspect(db):
    tables = db.execute("""
        SELECT c.relname, c.relkind::text, c.relrowsecurity, c.relispartition,
               current_schema()<>'shop' OR c.relowner=current_user::regrole,
               ARRAY(SELECT a.attname::text FROM pg_constraint k,
                         unnest(k.conkey) WITH ORDINALITY AS x(attnum,pos)
                     JOIN pg_attribute a ON a.attnum=x.attnum
                     WHERE k.conrelid=c.oid AND k.contype='p' AND a.attrelid=c.oid ORDER BY x.pos)
        FROM pg_class c WHERE c.relnamespace=current_schema()::regnamespace
          AND c.relkind IN ('r','p','m','f') AND c.relname <> 'alembic_version'
        ORDER BY c.relname COLLATE "C"
    """).fetchall()
    keys = {}
    for name, kind, rls, partition, owned, key in tables:
        if kind != "r" or rls or partition or not key or not owned:
            raise Refused(f"{name} 不是受支持的普通主键表或目标属主错误")
        keys[name] = key
    if TABLES != keys.keys():
        raise Refused("商城表清单不符：" + ", ".join(sorted(TABLES ^ keys.keys())))
    columns = db.execute("""
        SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
               a.attidentity::text,a.attgenerated::text,pg_get_expr(d.adbin,d.adrelid),
               t.typnamespace='pg_catalog'::regnamespace
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        JOIN pg_type t ON t.oid=a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace=current_schema()::regnamespace AND c.relkind='r'
          AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY c.relname COLLATE "C",a.attnum
    """).fetchall()
    if any(col[5] or not col[7] for col in columns):
        raise Refused("不支持生成列或自定义二进制类型")
    constraints = db.execute("""
        SELECT c.relname,k.conname,k.contype::text,pg_get_constraintdef(k.oid,true),
               k.convalidated,k.condeferrable,k.condeferred,
               r.relnamespace IS NULL OR r.relnamespace=c.relnamespace
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        LEFT JOIN pg_class r ON r.oid=k.confrelid
        WHERE c.relnamespace=current_schema()::regnamespace
        ORDER BY c.relname COLLATE "C",k.conname COLLATE "C"
    """).fetchall()
    if any(not c[4] or not c[7] for c in constraints):
        raise Refused("存在未验证约束或跨域外键")
    indexes = db.execute("""
        SELECT c.relname,idx.relname,am.amname,i.indisunique,i.indoption::text,
               ARRAY(SELECT pg_get_indexdef(i.indexrelid,j,true)
                     FROM generate_series(1,i.indnatts) j),
               ARRAY(SELECT opcname::text FROM unnest(i.indclass) WITH ORDINALITY d(op,pos)
                     JOIN pg_opclass o ON o.oid=d.op ORDER BY d.pos),
               pg_get_expr(i.indpred,i.indrelid)
        FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid
        JOIN pg_class idx ON idx.oid=i.indexrelid JOIN pg_am am ON am.oid=idx.relam
        WHERE c.relnamespace=current_schema()::regnamespace
        ORDER BY c.relname COLLATE "C",idx.relname COLLATE "C"
    """).fetchall()
    triggers = db.execute("""
        SELECT c.relname,t.tgname,t.tgenabled::text,t.tgtype,t.tgattr::text,p.proname,p.prosrc
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE c.relnamespace=current_schema()::regnamespace AND NOT t.tgisinternal
        ORDER BY c.relname COLLATE "C",t.tgname COLLATE "C"
    """).fetchall()
    if any(t[2] != "O" for t in triggers) or db.execute("""
        SELECT EXISTS (SELECT FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                       WHERE c.relnamespace=current_schema()::regnamespace
                         AND t.tgisinternal AND t.tgenabled <> 'O')
            OR EXISTS (SELECT FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid
                       WHERE c.relnamespace=current_schema()::regnamespace
                         AND NOT (i.indisvalid AND i.indisready))
    """).fetchone()[0]:
        raise Refused("有停用触发器或无效索引")
    sequences = db.execute("""
        SELECT s.relname,c.relname,a.attname,q.seqstart,q.seqmax,
               q.seqincrement,q.seqcycle,c.relnamespace=s.relnamespace
        FROM pg_class s JOIN pg_sequence q ON q.seqrelid=s.oid
        LEFT JOIN pg_depend d ON d.classid='pg_class'::regclass AND d.objid=s.oid
          AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i')
        LEFT JOIN pg_class c ON c.oid=d.refobjid
        LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=d.refobjsubid
        WHERE s.relnamespace=current_schema()::regnamespace ORDER BY s.relname COLLATE "C"
    """).fetchall()
    if any(not s[2] or s[5] != 1 or s[6] or not s[7] for s in sequences):
        raise Refused("序列必须属于商城列，步长为 1 且不循环")
    return Layout(keys, columns, constraints, indexes, triggers, sequences)


def next_value(last, called, largest, limit):
    value = last + int(called)
    if largest is not None:
        value = max(value, largest + 1)
    if value > limit:
        raise Refused("序列已耗尽")
    return value


def sequence_state(db, name):
    return db.execute(SQL("SELECT last_value,is_called FROM {}").format(ID(name))).fetchone()


def sequence_plan(db, layout):
    plan = {}
    for name, table, column, _, limit, *_ in layout.sequences:
        last, called = sequence_state(db, name)
        query = SQL("SELECT max({}) FROM {}").format(ID(column), ID(table))
        maximum = db.execute(query).fetchone()[0]
        plan[name] = {"last": last, "called": called, "max_id": maximum,
                      "restart": next_value(last, called, maximum, limit)}
    return plan


def check_empty(counts, seed):
    if seed != [(1, 0)] or counts.get(SEED) != 1:
        raise Refused("目标 0019 队列种子缺失或已被改动")
    if any(rows for name, rows in counts.items() if name != SEED):
        raise Refused("目标已有业务行，禁止重复覆盖")


def fresh_target(db, layout):
    # shop_owner 无需访问统一域。首次接管后补迁会绕过两端历史队列核对。
    if db.execute("""
        SELECT EXISTS (
            SELECT FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='unified' AND c.relname='cycle_cutover'
        )
    """).fetchone()[0]:
        raise Refused("目标已有 unified.cycle_cutover 接管登记，禁止补迁商城存量")
    counts = {t: db.execute(SQL("SELECT count(*) FROM {}").format(ID(t))).fetchone()[0]
              for t in layout.keys}
    check_empty(counts, db.execute("SELECT id, claims FROM catalog_queue_state").fetchall())
    for name, _, _, start, *_ in layout.sequences:
        if sequence_state(db, name) != (start, False):
            raise Refused("目标序列已被使用")


def export(table, keys):
    # 明确按主键输出。二进制 COPY 包含 NULL 和字段边界，也覆盖原件 bytea。
    return SQL("COPY (SELECT * FROM {} ORDER BY {}) TO STDOUT (FORMAT BINARY)").format(
        ID(table), SQL(", ").join(map(ID, keys))
    )


def evidence(db, layout):
    tables = {}
    for name, keys in layout.keys.items():
        digest = hashlib.sha256()
        with db.cursor() as cur, cur.copy(export(name, keys)) as outgoing:
            for chunk in outgoing:
                digest.update(chunk)
        count = db.execute(SQL("SELECT count(*) FROM {}").format(ID(name))).fetchone()[0]
        tables[name] = {"rows": count, "sha256": digest.hexdigest()}
    return tables


def transfer(src, dst, layout, plan):
    # ALTER CONSTRAINT 保留原 FK 本身。循环引用和晚于子表复制的父表在全量写完后检查。
    foreign_keys = [c for c in layout.constraints if c[2] == "f" and not c[5]]
    trigger_tables = sorted({t[0] for t in layout.triggers})
    for table, key, *_ in foreign_keys:
        dst.execute(SQL("ALTER TABLE {} ALTER CONSTRAINT {} DEFERRABLE").format(ID(table), ID(key)))
    for table in trigger_tables:
        dst.execute(SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(ID(table)))
    dst.execute("SET CONSTRAINTS ALL DEFERRED")
    dst.execute("DELETE FROM catalog_queue_state WHERE id=1 AND claims=0")
    for table, keys in layout.keys.items():
        with src.cursor() as reader, dst.cursor() as writer:
            with reader.copy(export(table, keys)) as outgoing, writer.copy(
                SQL("COPY {} FROM STDIN (FORMAT BINARY)").format(ID(table))
            ) as incoming:
                for chunk in outgoing:
                    incoming.write(chunk)
    dst.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for table in trigger_tables:
        dst.execute(SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(ID(table)))
    for table, key, *_ in foreign_keys:
        dst.execute(SQL("ALTER TABLE {} ALTER CONSTRAINT {} NOT DEFERRABLE").format(
            ID(table), ID(key)))
    for name, seq in plan.items():
        # setval 在事务失败后也会生效。RESTART 和表数据、触发器一起提交或回滚。
        dst.execute(SQL("ALTER SEQUENCE {} RESTART WITH {}").format(
            ID(name), sql.Literal(seq["restart"])))


def verify_destination(dst, layout, tables, plan):
    actual_layout = inspect(dst)
    if actual_layout != layout:
        raise Refused("目标约束或触发器未恢复")
    actual = evidence(dst, layout)
    changed = [name for name in tables if actual[name] != tables[name]]
    if changed:
        raise Refused("行数或内容摘要不符：" + ", ".join(changed))
    states = {name: sequence_state(dst, name) for name in plan}
    for name, seq in plan.items():
        if states[name] != (seq["restart"], False):
            raise Refused(f"序列 {name} 未对齐")
    return {"schema_sha256": checksum(asdict(actual_layout)), "tables": actual,
            "next_values": {name: value for name, (value, _) in states.items()}}


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def run(action, confirm=None):
    if action not in {"preflight", "apply", "verify"}:
        raise Refused("未知操作")
    if action == "apply" and not re.fullmatch("[0-9a-f]{64}", confirm or ""):
        raise Refused("写入前须提供预检 confirmation")
    if any(os.getenv(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS")):
        raise Refused("请移除影响连接或权限的 libpq 环境变量")
    source = connection_args(os.getenv("SHOP_SOURCE_DSN", ""))
    target = connection_args(os.getenv("UNIFIED_TARGET_DSN", ""))
    if source["dbname"] == target["dbname"]:
        raise Refused("源库和目标库必须使用不同库名")
    readonly = action != "apply"
    with connect(source, readonly=True) as src, connect(target, readonly=readonly) as dst:
        origin = setup(src, "public", source["dbname"], True)
        destination = setup(dst, "shop", target["dbname"], readonly)
        layout = inspect(src)
        if action == "apply":
            dst.execute(SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE NOWAIT").format(
                SQL(", ").join(ID("shop", t) for t in [*layout.keys, "alembic_version"])))
        target_layout = inspect(dst)
        if layout != target_layout:
            diff = [k for k in vars(layout) if getattr(layout, k) != getattr(target_layout, k)]
            raise Refused("两端商城结构不一致：" + ", ".join(diff))
        if action != "verify":
            fresh_target(dst, layout)
        if src.execute("SELECT id FROM catalog_queue_state").fetchall() != [(1,)]:
            raise Refused("源库队列单例缺失")
        tables = evidence(src, layout)
        plan = sequence_plan(src, layout)
        report = {"head": HEAD, "source": origin, "target": destination,
                  "schema_sha256": checksum(asdict(layout)), "tables": tables, "sequences": plan}
        token = checksum(report)
        if action == "apply":
            if confirm != token:
                raise Refused("预检与当前副本不一致，请重新核对")
            transfer(src, dst, layout, plan)
        if action != "preflight":
            report["verified_target"] = verify_destination(dst, layout, tables, plan)
        # 序列不受 REPEATABLE READ 快照保护，单独观察水位变化。
        if any(sequence_state(src, k) != (v["last"], v["called"]) for k, v in plan.items()):
            raise Refused("源库序列发生变化，请停写后重试")
    return {**report, "action": action, "confirmation": token}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "apply", "verify"))
    parser.add_argument("--confirm")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.action, args.confirm), indent=2, sort_keys=True))
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # PostgreSQL 的 DETAIL 与 COPY 上下文可能包含整行业务数据。
        print(f"数据库操作失败，SQLSTATE={exc.sqlstate or 'unknown'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
