"""已有 PN 推荐只用于人工确认；真实 PostgreSQL 验证身份召回与全局排序。"""

from time import perf_counter

import pytest
from sqlalchemy import event, select

from app.models import PN, User
from app.recognize_schemas import RecognizedCandidate
from app.services.pn import normalize_pn
from app.services.recognition_matches import _distance, match_recognized_candidates


def candidate(value, confidence=0.9):
    return RecognizedCandidate(raw_pn=value, pn_norm=normalize_pn(value), confidence=confidence)


def add(session, value, **fields):
    pn = PN(
        pn_display=value, pn_norm=normalize_pn(value),
        created_by=session.scalar(select(User.id).limit(1)), **fields
    )
    session.add(pn)
    session.flush()
    return pn


def known(result):
    return [item for item in result if item.pn is not None]


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_model_segment_precedes_nearby_model_and_preserves_original_new_choice(postgres_database):
    with postgres_database.sessions() as session:
        exact_segment = add(session, "XEON.6248R")
        nearby = add(session, "XEON.6240R")
        add(session, "UNRELATED", summary="CPU 6248R", brand="6248R", specs={"model": "6248R"})
        add(session, "PREFIX6248RSUFFIX")
        result = match_recognized_candidates(session, [candidate("6248r")])
        assert [item.pn.id for item in known(result)] == [exact_segment.id, nearby.id]
        assert [item.match_type for item in result] == ["similar", "similar", "new"]
        assert all(item.raw_pn == "6248r" and item.pn_norm == "6248R" for item in result)
        assert result[-1].pn is None


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_all_ocr_candidates_share_cap_and_exact_precedes_high_confidence_similar(postgres_database):
    with postgres_database.sessions() as session:
        for suffix in ["6240R", "6241R", "6242R", "6243R", "6244R", "6248R", "6249R"]:
            add(session, "XEON." + suffix)
        exact = add(session, "EXACT-999")
        result = match_recognized_candidates(
            session, [candidate("6248R", 0.99), candidate("EXACT-999", 0.2)]
        )
        assert len(known(result)) == 5
        assert result[0].pn.id == exact.id
        assert result[0].match_type == "exact"
        assert result[0].confidence == 0.2
        assert result[1].pn.pn_norm == "XEON.6248R"
        assert [(item.pn_norm, item.match_type) for item in result[5:]] == [("6248R", "new")]
        assert len({item.pn.id for item in known(result)}) == 5
        repeated = match_recognized_candidates(
            session, [candidate("6248R", 0.99), candidate("EXACT-999", 0.2)]
        )
        assert repeated == result


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_more_than_five_known_ocr_values_are_not_reclassified_as_new(postgres_database):
    with postgres_database.sessions() as session:
        values = [f"KNOWN-{i}" for i in range(8)]
        for value in values:
            add(session, value)
        result = match_recognized_candidates(session, [candidate(value) for value in values])
        assert len(result) == 5
        assert all(item.match_type == "exact" and item.pn is not None for item in result)


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_cross_ocr_dedup_prefers_actual_exact_identity_and_retains_similar_raw(postgres_database):
    with postgres_database.sessions() as session:
        main = add(session, "XEON.6248R")
        result = match_recognized_candidates(
            session, [candidate("6248R", 0.99), candidate("xeon.6248r", 0.4)]
        )
        assert len(known(result)) == 1
        assert result[0].pn.id == main.id and result[0].match_type == "exact"
        assert result[0].raw_pn == "xeon.6248r"
        assert result[1].raw_pn == "6248R" and result[1].match_type == "new"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_confirmed_alias_resolves_final_root_without_order_chain_inference(postgres_database):
    with postgres_database.sessions() as session:
        main = add(session, "FINAL-800")
        middle = add(session, "MIDDLE-700", merged_into_id=main.id, catalog_active=False)
        add(session, "ALIAS-600", merged_into_id=middle.id, catalog_active=False)
        unrelated = add(session, "OTHER-900", ordered_pns=["FINAL-800"])
        result = match_recognized_candidates(session, [candidate("alias-600")])
        assert [(item.pn.id, item.match_type) for item in result] == [(main.id, "exact")]
        assert all(item.pn.id != unrelated.id for item in result)


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_direct_order_recommends_actual_product_but_is_not_an_alias(postgres_database):
    with postgres_database.sessions() as session:
        ghost = add(session, "ORDER-100", catalog_active=False)
        received = add(session, "RECEIVED-200", ordered_pns=["ORDER-100"])
        chained = add(session, "THIRD-300", ordered_pns=["RECEIVED-200"])
        result = match_recognized_candidates(session, [candidate("ORDER-100")])
        assert [item.pn.id for item in known(result)] == [received.id]
        assert result[0].match_type == "similar"
        assert result[1].pn is None and result[1].pn_norm == "ORDER-100"
        assert {ghost.id, chained.id}.isdisjoint(item.pn.id for item in known(result))
        # 同一个编号真正成为实收商品后，其精确商品优先，订单方向仍不会合并商品。
        ghost.catalog_active = True
        session.flush()
        result = match_recognized_candidates(session, [candidate("ORDER-100")])
        assert result[0].pn.id == ghost.id and result[0].match_type == "exact"
        assert [item.pn.id for item in known(result)] == [ghost.id, received.id]
        assert all(item.pn is not None for item in result)


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_approximate_direct_order_recommends_product_without_following_that_order(
    postgres_database,
):
    with postgres_database.sessions() as session:
        received = add(session, "SERVER-555", ordered_pns=["XEON.6248R"])
        result = match_recognized_candidates(session, [candidate("6248R")])
        assert [item.pn.id for item in known(result)] == [received.id]
        assert result[0].match_type == "similar"
        assert result[-1].match_type == "new"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
@pytest.mark.parametrize("value", ["12", "CPU", "?*_%", "----", "1111"])
def test_short_and_noisy_ocr_does_not_fill_five_slots(postgres_database, value):
    with postgres_database.sessions() as session:
        add(session, "XEON.6248R")
        add(session, "PART-123")
        add(session, "CPU-1112")
        result = match_recognized_candidates(session, [candidate(value)])
        assert len(result) == 1 and result[0].match_type == "new"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_short_exact_is_valid_and_zero_stock_does_not_hide_product(postgres_database):
    with postgres_database.sessions() as session:
        target = add(session, "R2")
        result = match_recognized_candidates(session, [candidate("r2")])
        assert len(result) == 1 and result[0].pn.id == target.id
        assert result[0].match_type == "exact"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_suffix_difference_is_only_similar_and_full_model_is_exact(postgres_database):
    with postgres_database.sessions() as session:
        target = add(session, "DEMO5273CH0-YH9")
        result = match_recognized_candidates(session, [candidate("DEMO5273CH0-YH8")])
        assert result[0].pn.id == target.id and result[0].match_type == "similar"
        assert result[-1].match_type == "new"
        result = match_recognized_candidates(session, [candidate("DEMO5273CH0-YH9")])
        assert len(result) == 1 and result[0].match_type == "exact"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_matching_bounds_sql_results_at_catalog_scale(postgres_database):
    with postgres_database.sessions() as session:
        owner = session.scalar(select(User.id).limit(1))
        session.add_all([
            PN(pn_display=f"ITEM-{i:06}", pn_norm=f"ITEM-{i:06}", created_by=owner)
            for i in range(1427)
        ])
        add(session, "XEON.6248R")
        add(session, "XEON.6242R")
        statements = []

        def capture(_conn, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)

        event.listen(postgres_database.engine, "before_cursor_execute", capture)
        try:
            start = perf_counter()
            result = match_recognized_candidates(session, [candidate("6248R")])
            elapsed = perf_counter() - start
        finally:
            event.remove(postgres_database.engine, "before_cursor_execute", capture)
        assert [item.pn.pn_norm for item in known(result)] == ["XEON.6248R", "XEON.6242R"]
        assert len(statements) == 1 and "LIMIT" in statements[0]
        # 宽松回归预算防止意外全量 N+1；严格延迟以真实库只读测量为准。
        assert elapsed < 1


@pytest.mark.parametrize(
    "left,right,limit,expected",
    [("6248R", "6240R", 1, 1), ("6248R", "6248R", 1, 0), ("6248R", "1236248R99", 1, None)],
)
def test_bounded_edit_distance(left, right, limit, expected):
    assert _distance(left, right, limit) == expected


@pytest.mark.parametrize(
    "left,right,expected",
    [
        ("A" * 250 + "-YH900", "A" * 250 + "-YH900", 0),
        ("A" * 250 + "-YH900", "A" * 250 + "-YH901", 1),
        ("A" * 250 + "-YH900", "A" * 250 + "-YH911", 2),
        ("A" * 250 + "-YH900", "A" * 250 + "-ZH911", None),
        ("A" * 250 + "-YH900", "A" * 250 + "-YH90", 1),
        ("A" * 249 + "-YH900", "A" * 250 + "-YH901", 2),
    ],
)
def test_long_prefix_edit_distance_keeps_full_suffix(left, right, expected):
    assert _distance(left, right, 2) == expected


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_256_character_identity_keeps_suffix_in_matching(postgres_database):
    with postgres_database.sessions() as session:
        norm = "A" * 250 + "-YH900"
        target = add(session, norm)
        query = "A" * 250 + "-YH901"
        result = match_recognized_candidates(session, [candidate(query)])
        assert result[0].pn.id == target.id and result[0].match_type == "similar"
        assert result[0].pn_norm == query and result[-1].pn_norm == query
