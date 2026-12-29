"""D-0087 维保墙共享输入。失效、数据和发布状态在同一个数据库快照中读取。"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import Engine, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app import config
from app.business_time import business_today

# 变更计算口径或 payload 格式时同步递增。滚动升级时只消费自己能解释的代次。
RULES_VERSION = 2
_BUILD_LOCK = 0x49545350424F4152  # ITSPBOAR


@dataclass(frozen=True)
class SnapshotRow:
    project_id: str
    payload: dict
    paid: bool = False
    ratio: Decimal | None = None


def _rules() -> str:
    cutover = config.get_settings().maintenance_cutover_enabled
    return f"{RULES_VERSION}/{config.ACTIVE_STATUS_ONLY}/{config.ACTIVE_STATUS}/{cutover}"


# 同一套挂靠解析用于快照失效和单项目查询。原单、领用的归属以当前事务为准。
_LOCAL_CHANGES = """
    SELECT writer, target AS project_id FROM maintenance_board_event WHERE scope = 'project'
    UNION ALL
    SELECT e.writer, a.project_id FROM maintenance_board_event e
    JOIN maintenance_source_order_assignment a ON a.source_order_id = e.target AND a.is_active
    WHERE e.scope = 'order'
    UNION ALL
    SELECT e.writer, i.project_id FROM maintenance_board_event e
    JOIN maintenance_site_issue i ON i.issue_id = e.target
    WHERE e.scope = 'issue'
"""
_DIRTY = f"SELECT project_id FROM ({_LOCAL_CHANGES}) AS changed"
_COMMON = """
    SELECT COALESCE((SELECT catalog_generation FROM maintenance_board_publication), 0)
         + count(*) FROM maintenance_board_event WHERE scope IN ('global','request')
"""
_PROJECT_VERSION = text(f"""
    SELECT s.xmin::text, ({_COMMON}), (
        SELECT sha256(convert_to(coalesce(string_agg(writer::text, ',' ORDER BY writer), ''), 'UTF8'))
        FROM (SELECT DISTINCT writer FROM ({_LOCAL_CHANGES}) changes
              WHERE changes.project_id=:pid) visible
    ) FROM maintenance_board_snapshot s WHERE s.project_id=:pid
""")


def read_token(
    db: Session, *, today: date | None = None, catalog: bool = False, project_id: str | None = None,
) -> tuple:
    """读取业务版本。只比较相等性，不能按 ID 大小推断提交顺序。"""
    day = today or business_today()
    if catalog:
        # 型号解析依赖 dim_part、别名、池及成员，覆盖在 global/request 内。
        # 同一快照相加，发布清理时触发器只转移计数，实收、领用与项目写不影响它。
        return day, _rules(), "catalog", db.scalar(text(_COMMON))
    if project_id is not None:
        # xmin 只作该行被重建的标记。清理事件前看所有相关写事务，清理后看新行。
        # 未预热或项目消失时按全墙处理，不把缺失快照视为永远不变。
        row = db.execute(_PROJECT_VERSION, {"pid": project_id}).one_or_none()
        if row is not None:
            return day, _rules(), "project", project_id, row[0], row[1], bytes(row[2])
    # 清理与累加在发布事务内同时发生，同一笔业务写不因出队再打断一次查询。
    total = db.scalar(text("""
        SELECT business_generation + (SELECT count(*) FROM maintenance_board_event)
        FROM maintenance_board_publication
    """))
    if total is not None:
        return day, _rules(), "board", total
    # 首次发布前没有累计值。一个事务的事件同时可见，晚提交也会改变摘要。
    # 数值排序后按逗号分隔十进制事务号，事件积压也只向每个请求传输固定大小的摘要。
    generation, digest = db.execute(text("""
        SELECT (SELECT generation FROM maintenance_board_publication),
               sha256(convert_to(coalesce(string_agg(writer::text, ',' ORDER BY writer), ''), 'UTF8'))
        FROM (SELECT DISTINCT writer FROM maintenance_board_event) AS visible
    """)).one()
    return day, _rules(), generation, bytes(digest)


_CURRENT = """
    EXISTS (SELECT FROM maintenance_board_publication WHERE business_day=:day AND rules=:rules)
    AND NOT EXISTS (SELECT FROM maintenance_board_event WHERE scope='global')
"""


def load_sources(db: Session, today: date) -> dict | None:
    """Only globally tracked inputs contribute to the four-source readiness flags."""
    return db.scalar(text(f"SELECT sources FROM maintenance_board_publication WHERE {_CURRENT}"),
                     {"day": today, "rules": _rules()})


def _load(db: Session, today: date, project_ids: Collection[str] | None, *, signals: bool):
    if project_ids is not None and not project_ids:
        return []
    columns = "project_id, paid, ratio" if signals else "project_id, payload, paid, ratio"
    params = {"day": today, "rules": _rules()}
    subset = ""
    if project_ids is not None:
        subset = "AND project_id = ANY(:ids)"
        params["ids"] = list(project_ids)
    return db.execute(text(f"""
        SELECT {columns} FROM maintenance_board_snapshot
        WHERE {_CURRENT} AND project_id NOT IN ({_DIRTY}) {subset}
    """), params)


def load_rows(
    db: Session, *, today: date, project_ids: Collection[str] | None = None,
) -> dict[str, SnapshotRow]:
    return {
        row.project_id: SnapshotRow(*row)
        for row in _load(db, today, project_ids, signals=False)
    }


def load_signals(
    db: Session, *, today: date, project_ids: Collection[str],
) -> dict[str, tuple[bool, Decimal | None]]:
    return {
        pid: (paid, ratio)
        for pid, paid, ratio in _load(db, today, project_ids, signals=True)
    }


def encode_payload(value):
    """JSONB 的数字经默认驱动读取可能变成 float。金额和数量保留十进制原文。"""
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, dict):
        return {key: encode_payload(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [encode_payload(item) for item in value]
    return value


def decode_payload(value):
    if isinstance(value, dict):
        if value.keys() == {"$decimal"}:
            return Decimal(value["$decimal"])
        return {key: decode_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_payload(item) for item in value]
    return value


def order_inputs(db: Session, project_id: str, today: date) -> tuple[dict | None, dict | None]:
    """The order list uses the same project totals as the wall. None means read from source."""
    if (db.info.get("maintenance_snapshot") is not True
            or db.connection().get_isolation_level() != "REPEATABLE READ"):
        return None, None
    sources = load_sources(db, today)
    if sources is None:
        return None, None
    row = load_rows(db, today=today, project_ids=[project_id]).get(project_id)
    return sources, {project_id: decode_payload(row.payload["facts"])} if row else None


_PLAN = text(f"""
    SELECT EXISTS (SELECT FROM maintenance_board_event) AS pending,
           :force OR NOT ({_CURRENT}) AS full_refresh,
           ARRAY(
               SELECT p.project_id FROM maintenance_project p
               LEFT JOIN maintenance_board_snapshot s USING (project_id)
               WHERE s.project_id IS NULL OR p.project_id IN ({_DIRTY})
               ORDER BY p.project_id
           ) AS affected
""")
_STORE = text("""
    INSERT INTO maintenance_board_snapshot (project_id, payload, paid, ratio)
    VALUES (:project_id, :payload, :paid, :ratio)
    ON CONFLICT (project_id) DO UPDATE
    SET payload=excluded.payload, paid=excluded.paid, ratio=excluded.ratio
""").bindparams(bindparam("payload", type_=JSONB))


def _claim(db: Session) -> bool:
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    return db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _BUILD_LOCK})


class EventCompactor:
    """预计算停用后继续转移事件计数，不生成或复用项目输入。每个轮询进程一个实例。"""

    def __init__(self):
        self._started = False
        self._pending_generation: int | None = None

    def run(self, engine: Engine) -> int | None:
        with Session(engine, autoflush=False) as db, db.begin():
            if not _claim(db):
                return None
            generation, inactive, pending = db.execute(text("""
                SELECT (SELECT generation FROM maintenance_board_publication),
                       EXISTS (SELECT FROM maintenance_board_publication WHERE rules='inactive'),
                       EXISTS (SELECT FROM maintenance_board_event)
            """)).one()
            if self._started and not inactive and generation is not None:
                # 滚动更新时别的进程可能仍在正常发布。只有事件跨轮积压且发布代次没变，
                # 才接手清理，避免把刚刚重建好的项目输入反复撤下。
                confirmed = pending and self._pending_generation == generation
                self._pending_generation = generation if pending else None
                if not confirmed:
                    return 0
            if not inactive:
                # 撤掉旧项目行，所有进程的单项目缓存键都将切回全墙版本。保留累计列，
                # 仅标记发布无效，恢复预计算后 _PLAN 会强制覆盖全部项目。
                db.execute(text("""
                    INSERT INTO maintenance_board_publication (generation, business_day, rules, sources)
                    VALUES (txid_current(), :day, 'inactive', '{}')
                    ON CONFLICT (singleton) DO UPDATE
                    SET generation=excluded.generation, business_day=excluded.business_day,
                        rules=excluded.rules, sources=excluded.sources
                """), {"day": business_today()})
                db.execute(text("DELETE FROM maintenance_board_snapshot"))
            # 仅清理事务开始时可见的事件。由现有删除触发器在同一事务累计目录和全墙版本。
            removed = db.execute(text("DELETE FROM maintenance_board_event")).rowcount if pending else 0
        self._started = True
        self._pending_generation = None
        return removed


def rebuild(
    engine: Engine,
    build: Callable[[Session, list[str], date], Iterable[SnapshotRow]],
    *,
    today: date | None = None,
    force: bool = False,
) -> int | None:
    """非阻塞抢占单构建者。返回实际构建行数，锁忙返回 None。失败由事务整体回滚。"""
    with Session(engine, autoflush=False) as db, db.begin():
        if not _claim(db):
            return None
        started = business_today()
        day = today or started
        params = {"day": day, "rules": _rules()}
        pending, full, ids = db.execute(_PLAN, {**params, "force": force}).one()
        if full:
            ids = list(db.scalars(text("SELECT project_id FROM maintenance_project ORDER BY project_id")))
        elif not pending and not ids:
            return 0

        from app.services.maintenance_source_health import source_health
        sources = None if full else load_sources(db, day)
        if sources is None:
            sources = source_health(db)["sources"]
        db.info["building_board_sources"] = params["sources"] = sources
        if ids:
            expected = set(ids)
            rows = list(build(db, ids, day))
            if len(rows) != len(expected) or {row.project_id for row in rows} != expected:
                raise ValueError("项目墙快照必须恰好覆盖每个待刷新项目一次")
            db.execute(_STORE, [vars(row) for row in rows])
        if full or pending:
            db.execute(text("""
                DELETE FROM maintenance_board_snapshot s
                WHERE NOT EXISTS (SELECT FROM maintenance_project p WHERE p.project_id=s.project_id)
            """))
        if started != business_today():
            raise RuntimeError("项目墙重建跨上海业务日，放弃本轮发布")
        db.execute(text("""
            INSERT INTO maintenance_board_publication (generation, business_day, rules, sources)
            VALUES (txid_current(), :day, :rules, :sources)
            ON CONFLICT (singleton) DO UPDATE
            SET generation=excluded.generation, business_day=excluded.business_day,
                rules=excluded.rules, sources=excluded.sources
        """).bindparams(bindparam("sources", type_=JSONB)), params)
        # RR 下 DELETE 仅能看到构建开始时可见的事件。晚提交即使拿到更早的序号也保留。
        db.execute(text("DELETE FROM maintenance_board_event"))
        return len(ids)
