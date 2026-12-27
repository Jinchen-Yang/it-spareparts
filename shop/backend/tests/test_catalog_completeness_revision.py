"""SQL完整度与公开详情的空单位、Unicode词边界回归。"""

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models import PN, SKU
from app.services.catalog_tasks import completeness, completeness_conditions, valid_parameter


def test_positive_decimal_capacity_keeps_precision():
    assert valid_parameter("容量", {"value": 0.000001, "unit": "GB"})
    assert valid_parameter("容量", "0." + "0" * 400 + "1GB")
    assert not valid_parameter("容量", "0GB")
    assert not valid_parameter("容量", "0." + "0" * 400 + "GB")


def test_sql_completeness_handles_falsy_units_and_unicode_boundaries(postgres_database, users):
    variants = (
        [
            ("CPU", {"cores": {"value": 8, "unit": unit}, "socket": "LGA3647"})
            for unit in (None, False, 0, [], {})
        ]
        + [
            ("CPU", {"cores": "８ cores", "socket": "LGA3647"}),
            ("CPU", {"cores": "8.００ cores", "socket": "LGA3647"}),
        ]
        + [
            ("内存", {"capacity": "32GB", "generation": generation, "frequency": "3200MHz"})
            for generation in ("DDR4²", "²DDR4", "DDR4中", "中DDR4", "DDR4")
        ]
        + [
            ("硬盘", {alias: "32GB", "interface": "SAS", "尺寸": "SFF"})
            for alias in ("ﬆorage_capacity", "ﬅorage_capacity")
        ]
        + [
            ("硬盘", {"capacity": capacity, "interface": "SAS", "尺寸": "SFF"})
            for capacity in ({"value": 0.000001, "unit": "GB"}, "0." + "0" * 400 + "1GB")
        ]
    )
    with postgres_database.sessions.begin() as session:
        for index, (category, specs) in enumerate(variants):
            pn = PN(
                pn_norm=f"COMPLETE-REV-{index}",
                pn_display=f"COMPLETE-REV-{index}",
                created_by=users["admin"].id,
                brand="测试品牌",
                summary="简介",
                category_major=category,
                specs=specs,
            )
            session.add(pn)
            session.flush()
            session.add_all(
                SKU(pn_id=pn.id, grade=grade, title="标题", description="说明")
                for grade in ("good", "bad")
            )
    with postgres_database.sessions() as session:
        missing, conflict = completeness_conditions()
        rows = session.execute(select(PN, missing, conflict).options(selectinload(PN.skus)))
        differences = []
        for pn, sql_missing, sql_conflict in rows:
            detail = completeness(pn)
            if (bool(sql_missing), bool(sql_conflict)) != (
                bool(detail["missing_fields"]),
                bool(detail["conflicts"]),
            ):
                differences.append((pn.specs, detail, sql_missing, sql_conflict))
        assert not differences, differences


def test_sql_python_review_truthiness_and_exact_json_numbers(postgres_database, users):
    """持久JSONB的精度和各种真假值不能改变页面与SQL筛选的结论。"""
    import json

    from sqlalchemy import text

    variants = [
        ("CPU", '{"cores":1.00000000000000000001,"socket":"LGA"}', None),
        ("CPU", '{"cores":{"value":1.00000000000000000001},"socket":"LGA"}', None),
        ("硬盘", '{"capacity":{"value":1e-400,"unit":"GB"},"interface":"SAS","尺寸":"SFF"}', None),
        *[
            ("其他", "{}", value)
            for value in (True, False, None, 0, 1, "false", "", [], [0], {}, {"a": 0})
        ],
    ]
    with postgres_database.sessions.begin() as session:
        for index, (category, specs, review) in enumerate(variants):
            pn = PN(
                pn_norm=f"EXACT-JSON-{index}",
                pn_display=f"EXACT-JSON-{index}",
                created_by=users["admin"].id,
                brand="测试",
                summary="简介",
                category_major=category,
                itsp_snapshot={"needs_review": review},
            )
            session.add(pn)
            session.flush()
            session.execute(
                text("UPDATE pn SET specs=CAST(:specs AS jsonb) WHERE id=:id"),
                {"specs": specs, "id": pn.id},
            )
            session.add_all(
                SKU(pn_id=pn.id, grade=grade, title="标题", description="说明")
                for grade in ("good", "bad")
            )
    with postgres_database.sessions() as session:
        missing, conflict = completeness_conditions()
        rows = session.execute(select(PN, missing, conflict).options(selectinload(PN.skus)))
        for pn, sql_missing, sql_conflict in rows:
            detail = completeness(pn)
            assert (bool(sql_missing), bool(sql_conflict)) == (
                bool(detail["missing_fields"]),
                bool(detail["conflicts"]),
            ), (pn.pn_norm, json.dumps(pn.specs), detail, sql_missing, sql_conflict)
            if pn.pn_norm in {"EXACT-JSON-0", "EXACT-JSON-1"}:
                assert not detail["complete"]
            if pn.pn_norm == "EXACT-JSON-2":
                assert detail["complete"]
