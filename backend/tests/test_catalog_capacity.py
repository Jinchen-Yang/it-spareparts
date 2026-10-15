"""全目录容量：筛选先于分页，导出有界，保持已有完整度语义。"""

import csv
import io
from uuid import uuid4

from sqlalchemy import event, insert, select
from sqlalchemy.orm import selectinload

from app.models import PN, SKU
from app.services.catalog_tasks import completeness


def seed(database, actor, count):
    ids = [uuid4() for _ in range(count)]
    with database.sessions.begin() as session:
        session.execute(
            insert(PN),
            [
                dict(
                    id=identity,
                    pn_norm=f"CAP-{index:05}",
                    pn_display=f"CAP-{index:05}",
                    created_by=actor,
                    brand="测试品牌",
                    category_major="其他",
                    summary="简介",
                    search_text=f"CAP-{index:05}",
                )
                for index, identity in enumerate(ids)
            ],
        )
        session.execute(
            insert(SKU),
            [
                dict(pn_id=identity, grade=grade, title="标题", description="说明")
                for identity in ids
                for grade in ("good", "bad")
            ],
        )
    return ids


def test_full_catalog_tasks_filter_before_sql_page_and_only_hydrate_page(
    login_client, postgres_database, users
):
    ids = seed(postgres_database, users["admin"].id, 28475)
    with postgres_database.sessions.begin() as session:
        session.get(PN, ids[-1]).summary = ""
    client = login_client()
    loaded = []

    def track(instance, context):
        loaded.append(instance.id)

    event.listen(PN, "load", track)
    try:
        response = client.get("/api/catalog-tasks?status=incomplete&page_size=2")
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 1
        assert response.json()["items"][0]["pn_id"] == str(ids[-1])
        assert len(loaded) == 1
        response = client.get("/api/catalog-tasks?status=complete&page=2&page_size=2")
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 28474
        assert len(response.json()["items"]) == 2
        assert len(loaded) == 3
    finally:
        event.remove(PN, "load", track)


def test_sql_completeness_matches_public_detail_rules(login_client, postgres_database, users):
    ids = seed(postgres_database, users["admin"].id, 16)
    variants = [
        dict(category_major="CPU", specs={"核心数": "24核", "socket": "LGA3647"}),
        dict(category_major="CPU", specs={"核心数": "0核", "socket": "LGA3647"}),
        dict(
            category_major="内存",
            specs={
                "capacity": {"value": 32, "unit": "GB"},
                "generation": "DDR4",
                "frequency": "3200MT/s",
            },
        ),
        dict(
            category_major="内存",
            specs={"capacity": "0GB", "generation": "DDR4", "frequency": 3200},
        ),
        dict(category_major="SSD", specs={"容量": "960GB", "接口": "SATA", "尺寸": "M.2"}),
        dict(category_major="硬盘", specs={"容量": "0.8TB", "接口": "SAS", "尺寸": "2.5英寸"}),
        dict(brand=" n/a "),
        dict(source_conflicts={"brand": ["其他"]}),
        dict(source_conflicts={"brand": ["其他"]}, manual_catalog={"brand": "测试品牌"}),
        dict(source_conflicts={"specs.容量": ["其他"]}, manual_catalog={"specs": {"容量": None}}),
        dict(itsp_snapshot={"needs_review": True}),
        dict(category_major="内存", specs={"capacity": [32], "generation": True}),
        dict(
            category_major="CPU",
            specs={"CPU_CORES": "1.00 cores", "socket_type": {"value": "未知"}},
        ),
        dict(source_conflicts={"specs.容量": ["未被人工处理的来源冲突"]}),
        dict(
            category_major="CPU",
            specs={"cores": "8 cores", "core-s": "0 cores", "socket": "LGA3647"},
        ),
        dict(category_major="CPU", specs={"cpu\u00a0cores": "24\u00a0cores", "socket": "LGA3647"}),
    ]
    with postgres_database.sessions.begin() as session:
        for identity, values in zip(ids, variants):
            pn = session.get(PN, identity)
            for name, value in values.items():
                setattr(pn, name, value)
    with postgres_database.sessions() as session:
        products = session.scalars(select(PN).options(selectinload(PN.skus))).all()
        expected = {str(pn.id): completeness(pn) for pn in products}
    client = login_client()
    for status in ("all", "complete", "incomplete"):
        for reason in (None, "missing", "conflict"):
            response = client.get(
                "/api/catalog-tasks",
                params={
                    "status": status,
                    "page_size": 100,
                    **({"reason": reason} if reason else {}),
                },
            )
            assert response.status_code == 200, response.text
            actual = {item["pn_id"] for item in response.json()["items"]}
            wanted = {
                identity
                for identity, result in expected.items()
                if (status == "all" or result["complete"] == (status == "complete"))
                and (not reason or result["missing_fields" if reason == "missing" else "conflicts"])
            }
            assert actual == wanted, (status, reason, actual ^ wanted)
            assert response.json()["total"] == len(wanted)


def test_stock_export_full_catalog_is_bounded_sorted_and_formula_safe(
    login_client, postgres_database, users
):
    ids = seed(postgres_database, users["admin"].id, 10005)
    with postgres_database.sessions.begin() as session:
        session.get(PN, ids[0]).brand = "  =SUM(1,2)"
    statements = []

    def inspect(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    client = login_client()
    event.listen(postgres_database.engine, "before_cursor_execute", inspect)
    try:
        response = client.get("/api/exports/stock.csv")
        assert response.status_code == 200, response.text
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", inspect)
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1 + 10005 * 2
    assert rows[1][3] == "'  =SUM(1,2)"
    assert [row[0] for row in rows[1:]] == sorted(row[0] for row in rows[1:])
    assert all("FROM image" not in statement for statement in statements)
    pn_reads = [statement for statement in statements if "FROM pn" in statement]
    assert len(pn_reads) > 1
    assert all("LIMIT" in statement for statement in pn_reads)


def test_sql_completeness_preserves_python_whitespace_rules(login_client, postgres_database, users):
    ids = seed(postgres_database, users["admin"].id, 2)
    with postgres_database.sessions.begin() as session:
        first = session.get(PN, ids[0])
        first.category_major = "CPU"
        first.specs = {"cores": "\t24 cores\t", "socket": "LGA3647"}
        session.get(PN, ids[1]).brand = "\u3000unknown\u3000"
    response = login_client().get("/api/catalog-tasks?status=complete")
    assert response.status_code == 200, response.text
    assert {item["pn_id"] for item in response.json()["items"]} == {str(ids[0])}


def test_catalog_tasks_keep_pn_ascending_even_for_an_exact_search_match(
    login_client, postgres_database, users
):
    ids = seed(postgres_database, users["admin"].id, 3)
    with postgres_database.sessions.begin() as session:
        for identity, name in zip(ids, ("A-PN", "QUERY", "Z-PN")):
            pn = session.get(PN, identity)
            pn.pn_norm = pn.pn_display = name
            pn.search_text = "QUERY"
    client = login_client()
    for query in ("", "QUERY"):
        response = client.get("/api/catalog-tasks", params={"q": query, "status": "all"})
        assert response.status_code == 200, response.text
        assert [item["pn_display"] for item in response.json()["items"]] == [
            "A-PN",
            "QUERY",
            "Z-PN",
        ]
