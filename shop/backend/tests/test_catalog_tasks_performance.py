"""资料待办真实文本规模、完整度边界和分页快照回归。"""

import statistics
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, insert, select, text, update
from sqlalchemy.orm import selectinload

from app.models import PN, SKU
from app.services.catalog_tasks import completeness

pytestmark = pytest.mark.postgres


def seed(database, actor, count, *, description="完整说明", alternating_missing=False):
    identities = [uuid4() for _ in range(count)]
    with database.sessions.begin() as session:
        session.execute(
            insert(PN),
            [
                {
                    "id": identity,
                    "pn_norm": f"TASK-PERF-{index:05}",
                    "pn_display": f"TASK-PERF-{index:05}",
                    "created_by": actor,
                    "brand": "测试品牌",
                    "category_major": "CPU",
                    "summary": "处理器规格",
                    "specs": {"cores": "24 cores", "socket": "LGA3647"},
                }
                for index, identity in enumerate(identities)
            ],
        )
        session.execute(
            insert(SKU),
            [
                {
                    "pn_id": identity,
                    "grade": grade,
                    "qty_on_hand": 1,
                    "title": ""
                    if alternating_missing and index % 2 == 0 and grade == "bad"
                    else "商品标题",
                    "description": description,
                }
                for index, identity in enumerate(identities)
                for grade in ("good", "bad")
            ],
        )
        for table in ("pn", "sku", "catalog_task"):
            session.execute(text(f"ANALYZE {table}"))
    return identities


def test_default_tasks_with_product_descriptions_has_bounded_cost(
    login_client, postgres_database, users
):
    """默认 incomplete 请求；200 字说明在 e2e 现有文本长度范围内。"""
    identities = seed(
        postgres_database,
        users["admin"].id,
        1700,
        description=("服务器处理器商品规格及兼容平台说明。" * 20)[:200],
        alternating_missing=True,
    )
    expected = [str(identity) for identity in sorted(identities[::2])]
    client = login_client()
    selects = []

    def track(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            selects.append(statement)

    samples, query_counts = [], []
    event.listen(postgres_database.engine, "before_cursor_execute", track)
    try:
        for page_size in (20, 20, 20, 100):
            selects.clear()
            start = time.perf_counter()
            response = client.get("/api/catalog-tasks", params={"page_size": page_size})
            elapsed = (time.perf_counter() - start) * 1000
            if page_size == 20:
                samples.append(elapsed)
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["total"] == len(expected)
            assert [item["pn_id"] for item in payload["items"]] == expected[:page_size]
            assert all(
                [field["field"] for field in item["completeness"]["missing_fields"]]
                == ["bad_title"]
                for item in payload["items"]
            )
            query_counts.append(len(selects))
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", track)
    print(f"[catalog-tasks] 1700 PN 默认首页 ms={samples}; SELECT 数={query_counts}")
    # 同样的请求范围，扩大页面不能增加逐商品查询；允许认证和批量关联读取。
    assert query_counts[-1] == query_counts[0]
    assert max(query_counts) <= 8
    # 真实旧路径约秒级；1 秒预算留出本机测试调度余量，不要求线上级延迟。
    assert statistics.median(samples) < 1000, samples


def test_task_text_presence_matches_detail_for_placeholders_and_unicode(
    login_client, postgres_database, users
):
    # Python str.strip 的 29 个空白字符；分别覆盖控制字符和 Unicode 空白。
    whitespace = "".join(
        chr(value)
        for value in [
            *range(9, 14),
            *range(28, 33),
            133,
            160,
            5760,
            *range(8192, 8203),
            8232,
            8233,
            8239,
            8287,
            12288,
        ]
    )
    values = [
        "",
        whitespace,
        "-",
        "--",
        "未知",
        "待填",
        "待确认",
        "unknown",
        "n/a",
        "null",
        "none",
        whitespace + "UnKnOwN" + whitespace,
        "unKnown",
        "false",
        "0",
        "[]",
        "{}",
        "UNKNOWN处理器",
        "unknownx",
        "unknown\u200b",
        "unknown" + " " * 200 + "描述",
        " " * 200 + "unknown" + " " * 200,
        "有效商品描述" * 40 + whitespace,
    ]
    fields = [
        "brand",
        "category_major",
        "summary",
        "good_title",
        "good_description",
        "bad_title",
        "bad_description",
    ]
    limits = {"brand": 100, "category_major": 100, "good_title": 200, "bad_title": 200}
    cases = [
        (field, value)
        for field in fields
        for value in values
        if len(value) <= limits.get(field, float("inf"))
    ]
    identities = seed(postgres_database, users["admin"].id, len(cases))
    with postgres_database.sessions.begin() as session:
        for identity, (field, value) in zip(identities, cases):
            if field in {"brand", "category_major", "summary"}:
                session.execute(update(PN).where(PN.id == identity).values({field: value}))
            else:
                grade, attribute = field.split("_", 1)
                session.execute(
                    update(SKU)
                    .where(SKU.pn_id == identity, SKU.grade == grade)
                    .values({attribute: value})
                )
    with postgres_database.sessions() as session:
        expected = {
            str(pn.id): completeness(pn)
            for pn in session.scalars(select(PN).options(selectinload(PN.skus)))
        }
    client = login_client()
    for status in ("all", "complete", "incomplete"):
        wanted = {
            identity: result
            for identity, result in expected.items()
            if status == "all" or result["complete"] == (status == "complete")
        }
        actual = {}
        for page in range(1, (len(wanted) + 99) // 100 + 1):
            response = client.get(
                "/api/catalog-tasks", params={"status": status, "page": page, "page_size": 100}
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["total"] == len(wanted)
            actual.update({item["pn_id"]: item["completeness"] for item in payload["items"]})
        assert actual == wanted
        beyond = client.get("/api/catalog-tasks", params={"status": status, "page": 999}).json()
        assert beyond["items"] == []
        assert beyond["total"] == len(wanted)
    empty = client.get("/api/catalog-tasks", params={"q": "NO-SUCH-TASK"}).json()
    assert empty["items"] == []
    assert empty["total"] == 0


def test_task_sku_edit_after_selection_keeps_count_page_and_details_snapshot(
    login_client, postgres_database, users
):
    identities = seed(postgres_database, users["admin"].id, 2, alternating_missing=True)
    client = login_client()
    fired = False

    def edit_after_selection(connection, cursor, statement, parameters, context, many):
        nonlocal fired
        if not fired and "FROM pn" in statement:
            fired = True
            with postgres_database.sessions.begin() as writer:
                writer.execute(update(SKU).where(SKU.pn_id.in_(identities)).values(description=""))

    event.listen(postgres_database.engine, "after_cursor_execute", edit_after_selection)
    try:
        response = client.get("/api/catalog-tasks")
    finally:
        event.remove(postgres_database.engine, "after_cursor_execute", edit_after_selection)
    assert fired
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["total"] == 1
    assert [item["pn_id"] for item in payload["items"]] == [str(identities[0])]
    assert [item["field"] for item in payload["items"][0]["completeness"]["missing_fields"]] == [
        "bad_title"
    ]
    refreshed = client.get("/api/catalog-tasks").json()
    assert refreshed["total"] == 2
    assert all(
        {"good_description", "bad_description"}
        <= {field["field"] for field in item["completeness"]["missing_fields"]}
        for item in refreshed["items"]
    )


def test_task_jit_setting_is_local_to_request_transaction(login_client, postgres_database, users):
    seed(postgres_database, users["admin"].id, 1, alternating_missing=True)
    client = login_client()
    observed = []
    engine = postgres_database.engine
    with engine.begin() as connection:
        initial = connection.scalar(text("SHOW jit"))
        connection.execute(text("SET SESSION jit = on"))
        pooled_connection = connection.connection.driver_connection

    def inspect_query(connection, cursor, statement, parameters, context, many):
        if "FROM pn" in statement:
            assert connection.connection.driver_connection is pooled_connection
            # 独立原生 cursor 保留主查询尚未读取的结果，也不递归触发监听器。
            with pooled_connection.cursor() as probe:
                probe.execute("SHOW jit")
                observed.append(probe.fetchone()[0])

    event.listen(engine, "after_cursor_execute", inspect_query)
    try:
        response = client.get("/api/catalog-tasks")
        assert response.status_code == 200, response.text
        assert observed and set(observed) == {"off"}
        with engine.connect() as connection:
            assert connection.connection.driver_connection is pooled_connection
            assert connection.scalar(text("SHOW jit")) == "on"
    finally:
        event.remove(engine, "after_cursor_execute", inspect_query)
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('jit', :initial, false)"), {"initial": initial}
            )
