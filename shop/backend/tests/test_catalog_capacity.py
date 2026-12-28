"""全目录容量：筛选先于分页，导出有界，保持已有完整度语义。"""

import csv
import io
import random
import time
from uuid import uuid4

from sqlalchemy import event, insert, select, text, update
from sqlalchemy.orm import selectinload

from app.models import PN, SKU
from app.services.catalog_tasks import completeness, completeness_conditions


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
    # 模拟刚批量导入、尚未 ANALYZE 的目录；禁止后台分析抢先修复估算，
    # 防止聚合连接在低估 PN 行数时逐行重扫整个 SKU 结果集的回归。
    with postgres_database.sessions.begin() as session:
        for table in ("pn", "sku"):
            session.execute(text(f"ALTER TABLE {table} SET (autovacuum_enabled = false)"))
    ids = seed(postgres_database, users["admin"].id, 28475)
    with postgres_database.sessions.begin() as session:
        session.get(PN, ids[-1]).summary = ""
    client = login_client()
    loaded = []

    def track(instance, context):
        loaded.append(instance.id)

    event.listen(PN, "load", track)
    try:
        response = client.get("/api/catalog-tasks?status=incomplete&page_size=2&scope=all")
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 1
        assert response.json()["items"][0]["pn_id"] == str(ids[-1])
        assert len(loaded) == 1
        response = client.get("/api/catalog-tasks?status=complete&page=2&page_size=2&scope=all")
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 28474
        assert len(response.json()["items"]) == 2
        assert len(loaded) == 3
    finally:
        event.remove(PN, "load", track)


def test_sql_completeness_matches_public_detail_rules(login_client, postgres_database, users):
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
        dict(
            category_major="CPU", specs={"cores": {"value": 8, "unit": None}, "socket": "LGA3647"}
        ),
        dict(category_major="CPU", specs={"cores": {"value": 8}, "socket": "LGA3647"}),
        dict(
            category_major="CPU", specs={"cores": {"value": 8, "unit": "None"}, "socket": "LGA3647"}
        ),
    ]
    ids = seed(postgres_database, users["admin"].id, len(variants))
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
                    "scope": "all",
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
    response = login_client().get("/api/catalog-tasks?status=complete&scope=all")
    assert response.status_code == 200, response.text
    assert {item["pn_id"] for item in response.json()["items"]} == {str(ids[0])}


def test_sql_completeness_unicode_and_seeded_differential(postgres_database, users):
    # 固定反例 + 固定随机种子，对照已有详情规则；不按SQL重算期望。
    rng = random.Random(450021)
    variants = [
        ("CPU", {"cores": "8２ cores", "socket": "LGA3647"}),
        ("CPU", {"cores": "8", "ſocket": "LGA3647"}),
        ("内存", {"capacity": "３２GB", "generation": "DDR4", "frequency": "３２００MHz"}),
        ("硬盘", {"capacity": "１.５TB", "interface": "SAS", "尺寸": "２.５英寸"}),
    ]
    for _ in range(160):
        category = rng.choice(["CPU", "CPU中文", "中CPU", "diſk", "DİMM", "内存", "SSD", "其他"])
        specs = {
            rng.choice(["cores", "COREſ", "核心数", "core-s"]): rng.choice(
                ["8 cores", "8２核", {"value": 8, "unit": None}, "0 cores", "8 None"]
            ),
            rng.choice(["socket", "ſocket", "插槽"]): "LGA3647",
            "capacity": rng.choice(
                ["32GB", "３２GB", "０GB", "1e3GB", {"value": 32, "unit": "GB"}]
            ),
            "generation": rng.choice(["DDR4", "中DDR4", "DDR4中", "DDR4_", "LPDDR5"]),
            "frequency": rng.choice(["3200MT/s", "３２００MHz", "3200", True, None]),
            "interface": "SAS",
            "尺寸": rng.choice(["SFF", "ſff", "SFF中", "２.５英寸", "2.5英寸"]),
        }
        variants.append((category, specs))
    ids = seed(postgres_database, users["admin"].id, len(variants))
    with postgres_database.sessions.begin() as session:
        for identity, (category, specs) in zip(ids, variants):
            pn = session.get(PN, identity)
            pn.category_major, pn.specs = category, specs
    with postgres_database.sessions() as session:
        missing, conflict = completeness_conditions()
        rows = session.execute(select(PN, missing, conflict).options(selectinload(PN.skus))).all()
        differences = []
        for pn, sql_missing, sql_conflict in rows:
            detail = completeness(pn)
            if (bool(sql_missing), bool(sql_conflict)) != (
                bool(detail["missing_fields"]),
                bool(detail["conflicts"]),
            ):
                differences.append((pn.category_major, pn.specs, detail, sql_missing, sql_conflict))
        assert not differences, "\n".join(
            str(
                (
                    cat,
                    specs,
                    detail["rule"],
                    [x["field"] for x in detail["missing_fields"]],
                    missing,
                )
            )
            for cat, specs, detail, missing, _ in differences
        )


def test_catalog_tasks_order_by_stock_then_unique_id_even_for_exact_search(
    login_client, postgres_database, users
):
    ids = seed(postgres_database, users["admin"].id, 4)
    with postgres_database.sessions.begin() as session:
        for identity, name, quantities in zip(
            ids, ("A-PN", "QUERY", "Z-PN", "B-PN"), ((2, 3), (1, 0), (4, 1), (0, 0))
        ):
            pn = session.get(PN, identity)
            pn.pn_norm = pn.pn_display = name
            pn.search_text = "QUERY"
            for sku in session.scalars(select(SKU).where(SKU.pn_id == identity)):
                sku.qty_on_hand = quantities[0 if sku.grade == "good" else 1]
    expected = sorted(ids[:1] + ids[2:3]) + [ids[1], ids[3]]
    client = login_client()
    for query in ("", "QUERY"):
        seen = []
        for page in (1, 2):
            response = client.get(
                "/api/catalog-tasks",
                params={"q": query, "status": "all", "scope": "all", "page_size": 2, "page": page},
            )
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 4
            seen.extend(item["pn_id"] for item in response.json()["items"])
        assert seen == [str(identity) for identity in expected]


def test_catalog_tasks_count_and_page_share_snapshot(login_client, postgres_database, users):
    ids = seed(postgres_database, users["admin"].id, 2)
    with postgres_database.sessions.begin() as session:
        for identity in ids:
            session.get(PN, identity).summary = ""
    fired = False

    def write_after_count(connection, cursor, statement, parameters, context, many):
        nonlocal fired
        if not fired and "SELECT count(*)" in statement and "FROM pn" in statement:
            fired = True
            with postgres_database.sessions.begin() as writer:
                writer.get(PN, ids[0]).summary = "另一人刚补完的资料"

    client = login_client()
    event.listen(postgres_database.engine, "after_cursor_execute", write_after_count)
    try:
        response = client.get("/api/catalog-tasks?status=incomplete&scope=all")
    finally:
        event.remove(postgres_database.engine, "after_cursor_execute", write_after_count)
    assert fired
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert len(response.json()["items"]) == 2
    assert all(item["summary"] == "" for item in response.json()["items"])


def test_default_scope_first_page_cost_at_full_catalog_scale(
    login_client, postgres_database, users
):
    """D-36 规模基线：约 3 万 PN（其中 1500 有库存）下两种范围的首屏成本与索引路径。

    打印默认/全部的商品列表与资料待办首页耗时（3 次采样，含 HTTP 与序列化），
    并 EXPLAIN 确认有库存条件可走 sku(pn_id) 索引；查看输出用 pytest -s。
    """
    ids = seed(postgres_database, users["admin"].id, 30000)
    stocked = 1500
    with postgres_database.sessions.begin() as session:
        session.execute(
            update(SKU)
            .where(SKU.pn_id.in_(ids[:stocked]), SKU.grade == "good")
            .values(qty_on_hand=1)
        )
    client = login_client()
    for label, path, params, expected in (
        ("商品列表 in_stock", "/api/pn", {}, stocked),
        ("商品列表 all", "/api/pn", {"stock": "all"}, 30000),
        ("资料待办 default", "/api/catalog-tasks", {"status": "all"}, stocked),
        ("资料待办 all", "/api/catalog-tasks", {"status": "all", "scope": "all"}, 30000),
    ):
        samples = []
        for _ in range(3):
            start = time.perf_counter()
            response = client.get(path, params={**params, "page_size": 20})
            samples.append((time.perf_counter() - start) * 1000)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["total"] == expected, label
        assert len(payload["items"]) == 20, label
        print(
            f"[scale] {label}: total={expected} 首页耗时(ms)="
            + ",".join(f"{value:.0f}" for value in samples)
        )
    # 页查询的原型：与 list_pn 空 q 时同形（created_at 倒序 + id），分别带/不带 EXISTS。
    page_in_stock = (
        "SELECT pn.id FROM pn WHERE pn.catalog_active AND pn.merged_into_id IS NULL"
        " AND EXISTS (SELECT 1 FROM sku WHERE sku.pn_id = pn.id AND sku.qty_on_hand > 0)"
        " ORDER BY pn.created_at DESC, pn.id LIMIT 20"
    )
    page_all = (
        "SELECT pn.id FROM pn WHERE pn.catalog_active AND pn.merged_into_id IS NULL"
        " ORDER BY pn.created_at DESC, pn.id LIMIT 20"
    )
    with postgres_database.engine.connect() as connection:
        indexes = set(
            connection.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'sku'")
            ).scalars()
        )
        assert any("pn_id" in name for name in indexes)
        for label, statement in (("in_stock", page_in_stock), ("all", page_all)):
            plan = "\n".join(
                connection.execute(text("EXPLAIN ANALYZE " + statement)).scalars()
            )
            print(f"[scale] /api/pn {label} 页查询计划：\n{plan}")
        connection.rollback()
        with connection.begin():
            connection.execute(text("SET LOCAL enable_seqscan = off"))
            forced = "\n".join(connection.execute(text("EXPLAIN " + page_in_stock)).scalars())
        assert "sku_pn_id" in forced, forced
