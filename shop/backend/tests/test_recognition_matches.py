"""已有 PN 推荐只用于人工确认；真实 PostgreSQL 验证身份召回与全局排序。"""

import pytest
from sqlalchemy import event, select

from app.models import PN, User
from app.recognize_schemas import RecognizedCandidate
from app.services import recognition_matches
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
def test_matching_bounds_sql_results_at_catalog_scale(postgres_database, monkeypatch):
    with postgres_database.sessions() as session:
        owner = session.scalar(select(User.id).limit(1))
        session.add_all([
            PN(pn_display=f"ITEM-{i:06}", pn_norm=f"ITEM-{i:06}", created_by=owner)
            for i in range(1427)
        ])
        add(session, "XEON.6248R")
        add(session, "XEON.6242R")
        queries = [candidate("6248R")]
        statements = []

        def capture(_conn, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)

        # 确定性召回守护替代墙钟断言：包装计数模块级 _distance（行为不变），
        # LIMIT 失效导致全量召回时编辑距离调用会远超每候选 4 倍池上限。
        distance_calls = []
        real_distance = recognition_matches._distance

        def counting_distance(left, right, limit):
            distance_calls.append(1)
            return real_distance(left, right, limit)

        monkeypatch.setattr(recognition_matches, "_distance", counting_distance)
        event.listen(postgres_database.engine, "before_cursor_execute", capture)
        try:
            result = match_recognized_candidates(session, queries)
        finally:
            event.remove(postgres_database.engine, "before_cursor_execute", capture)
        assert [item.pn.pn_norm for item in known(result)] == ["XEON.6248R", "XEON.6242R"]
        assert len(statements) == 1 and "LIMIT" in statements[0]
        assert len(distance_calls) <= recognition_matches._POOL_LIMIT * len(queries) * 4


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


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
@pytest.mark.parametrize(
    ("query", "stored"),
    [
        # 生产实例：OCR 正确、编辑距离 2，但型号主体不同，是另一种商品（CPU/硬盘）。
        ("P00643-003", "P00653-001"),
        ("760657-001", "762457-001"),
    ],
)
def test_two_edit_without_shared_model_prefix_is_not_similar(postgres_database, query, stored):
    with postgres_database.sessions() as session:
        add(session, stored)
        result = match_recognized_candidates(session, [candidate(query)])
        assert [item.match_type for item in result] == ["new"]


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_two_edit_with_shared_model_prefix_stays_similar(postgres_database):
    with postgres_database.sessions() as session:
        # 同家族不同容量的硬盘：前缀一致，差异集中在尾段。
        target = add(session, "HUC101818CS4200", category_major="硬盘")
        result = match_recognized_candidates(session, [candidate("HUC101812CS4204")])
        assert result[0].pn.id == target.id and result[0].match_type == "similar"
        assert result[-1].match_type == "new"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_trusted_category_excludes_mismatched_similar_but_keeps_exact_flagged(postgres_database):
    with postgres_database.sessions() as session:
        cpu_exact = add(session, "P00643-003", category_major="处理器")
        cpu_similar = add(session, "XEON.6248R", category_major="处理器")
        disk = add(session, "HUC101812CS4204", category_major="硬盘")
        result = match_recognized_candidates(
            session,
            [candidate("P00643-003"), candidate("6248R"), candidate("HUC101812CS4204")],
            item_category="硬盘",
            category_confidence=0.9,
        )
        by_norm = {item.pn_norm: item for item in result if item.pn is not None}
        # exact 品类不符仍保留并显著标注，交给人工判断是否库内品类错了。
        assert by_norm["P00643-003"].pn.id == cpu_exact.id
        assert by_norm["P00643-003"].match_type == "exact"
        assert by_norm["P00643-003"].category_consistency == "mismatch"
        # 品类不符的近似不再与正确候选平级出现，原识别值回到新 PN 列表。
        assert all(item.pn is None or item.pn.id != cpu_similar.id for item in result)
        assert any(
            item.pn_norm == "6248R" and item.pn is None and item.match_type == "new"
            for item in result
        )
        assert by_norm["HUC101812CS4204"].category_consistency == "consistent"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_exact_tier_orders_consistent_before_unknown_before_mismatch(postgres_database):
    with postgres_database.sessions() as session:
        mismatched = add(session, "DISK-100", category_major="处理器")
        unmapped = add(session, "MIXED-300", category_major="服务器配件")
        consistent = add(session, "DISK-200", category_major="硬盘")
        result = match_recognized_candidates(
            session,
            [
                candidate("DISK-100", 0.99),
                candidate("MIXED-300", 0.6),
                candidate("DISK-200", 0.5),
            ],
            item_category="硬盘",
            category_confidence=0.9,
        )
        # 同一 exact 层级内：一致在前、未知居中、不符垫后；识别置信度最高的
        # 不符命中（0.99）不能翻盘，但仍保留并带 mismatch 标注供前端红显。
        assert [item.pn.id for item in known(result)] == [consistent.id, unmapped.id, mismatched.id]
        assert all(item.match_type == "exact" for item in known(result))
        by_pn = {item.pn.pn_norm: item for item in known(result)}
        assert by_pn["DISK-200"].category_consistency == "consistent"
        assert by_pn["MIXED-300"].category_consistency == "unknown"
        assert by_pn["DISK-100"].category_consistency == "mismatch"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_ordered_whole_value_hit_is_similar_and_excluded_by_trusted_category(postgres_database):
    with postgres_database.sessions() as session:
        received = add(session, "RECEIVED-200", ordered_pns=["ORDER-100"], category_major="处理器")

        def run(category_confidence):
            return match_recognized_candidates(
                session,
                [candidate("ORDER-100", 0.9)],
                item_category="硬盘",
                category_confidence=category_confidence,
            )

        # 品类可信且不符：下单编号整值命中按 similar 处理并被剔除，原识别值
        # 只以新 PN 出现——下单编号只是辅助编号，不能凭它跨品类推荐商品。
        trusted = run(0.9)
        assert known(trusted) == []
        assert [(item.pn_norm, item.match_type) for item in trusted] == [("ORDER-100", "new")]
        # 同一数据品类不可信时该命中以 similar 出现，钉住差异来自品类剔除。
        untrusted = run(None)
        assert [(item.pn.id, item.match_type) for item in known(untrusted)] == [
            (received.id, "similar")
        ]


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_unmappable_catalog_category_is_unknown_not_mismatch(postgres_database):
    with postgres_database.sessions() as session:
        mixed = add(session, "MIXED-100", category_major="服务器配件")
        board = add(session, "BOARD-200", category_major="服务器配件", category_minor="系统主板")
        result = match_recognized_candidates(
            session,
            [candidate("MIXED-100"), candidate("BOARD-200")],
            item_category="主板",
            category_confidence=0.9,
        )
        by_norm = {item.pn_norm: item for item in result}
        assert by_norm["MIXED-100"].category_consistency == "unknown"
        assert by_norm["MIXED-100"].match_type == "exact"
        # minor 更具体：服务器配件下的系统主板按主板参与比对。
        assert by_norm["BOARD-200"].category_consistency == "consistent"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_untrusted_category_keeps_existing_behavior_without_markers(postgres_database):
    with postgres_database.sessions() as session:
        cpu = add(session, "XEON.6248R", category_major="处理器")
        for category, confidence in (("unknown", 0.99), ("硬盘", 0.5), (None, 0.9), ("硬盘", None)):
            result = match_recognized_candidates(
                session,
                [candidate("6248R")],
                item_category=category,
                category_confidence=confidence,
            )
            assert [item.pn.id for item in known(result)] == [cpu.id]
            assert all(item.category_consistency is None for item in result)


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_trusted_category_keeps_consistent_and_unknown_similar(postgres_database):
    with postgres_database.sessions() as session:
        # 品类可信时只剔除“品类不符”的近似；一致与不可归并（未知）的近似必须保留，
        # 否则退化为“可信即剔除全部近似”也不会被其他用例发现。
        disk = add(session, "HUC101818CS4200", category_major="硬盘")
        mixed = add(session, "MIXED-ABC100", category_major="服务器配件")
        result = match_recognized_candidates(
            session,
            [candidate("HUC101812CS4204"), candidate("MIXED-ABC101")],
            item_category="硬盘",
            category_confidence=0.9,
        )
        by_norm = {item.pn_norm: item for item in result if item.pn is not None}
        # pn_norm 保留触发匹配的原始识别值，pn 才是命中的库内目标。
        assert by_norm["HUC101812CS4204"].pn.id == disk.id
        assert by_norm["HUC101812CS4204"].match_type == "similar"
        assert by_norm["HUC101812CS4204"].category_consistency == "consistent"
        assert by_norm["MIXED-ABC101"].pn.id == mixed.id
        assert by_norm["MIXED-ABC101"].match_type == "similar"
        assert by_norm["MIXED-ABC101"].category_consistency == "unknown"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
@pytest.mark.parametrize(
    ("confidence", "excluded"),
    [(0.6, True), (1.0, True), (0.59, False)],
)
def test_category_confidence_trust_boundary(postgres_database, confidence, excluded):
    with postgres_database.sessions() as session:
        cpu_similar = add(session, "XEON.6248R", category_major="处理器")
        result = match_recognized_candidates(
            session,
            [candidate("6248R")],
            item_category="硬盘",
            category_confidence=confidence,
        )
        shown = any(item.pn is not None and item.pn.id == cpu_similar.id for item in result)
        assert shown is not excluded
        markers = {item.category_consistency for item in result}
        if excluded:
            assert "mismatch" not in markers
        else:
            assert markers == {None}


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_alias_consistency_uses_root_category(postgres_database):
    with postgres_database.sessions() as session:
        # 商品品类以主商品为准：别名行自身的品类不参与一致性判定。
        main = add(session, "FINAL-800", category_major="处理器")
        add(session, "ALIAS-600", merged_into_id=main.id, catalog_active=False, category_major="硬盘")
        result = match_recognized_candidates(
            session,
            [candidate("ALIAS-600")],
            item_category="处理器",
            category_confidence=0.9,
        )
        assert result[0].pn.id == main.id and result[0].match_type == "exact"
        assert result[0].category_consistency == "consistent"


@pytest.mark.postgres
@pytest.mark.usefixtures("users")
def test_all_candidates_share_one_batched_pool_statement(postgres_database, monkeypatch):
    with postgres_database.sessions() as session:
        owner = session.scalar(select(User.id).limit(1))
        session.add_all([
            PN(pn_display=f"ITEM-{i:06}", pn_norm=f"ITEM-{i:06}", created_by=owner)
            for i in range(1200)
        ])
        add(session, "XEON.6248R")
        queries = ["6248R", "EXACT-999", "HUC101812CS4204", "P00643-003", "760657-001", "0B36262", "R2"]
        statements = []

        def capture(_conn, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)

        # 同上的确定性召回守护：计数 _distance 调用，不做墙钟断言。
        distance_calls = []
        real_distance = recognition_matches._distance

        def counting_distance(left, right, limit):
            distance_calls.append(1)
            return real_distance(left, right, limit)

        monkeypatch.setattr(recognition_matches, "_distance", counting_distance)
        event.listen(postgres_database.engine, "before_cursor_execute", capture)
        try:
            result = match_recognized_candidates(session, [candidate(value) for value in queries])
        finally:
            event.remove(postgres_database.engine, "before_cursor_execute", capture)
        assert len(known(result)) == 1
        # 逐候选串行召回改为单条 UNION ALL：7 个候选一次往返（无别名链时不再有根解析查询）。
        assert len(statements) == 1 and "UNION ALL" in statements[0]
        assert len(distance_calls) <= recognition_matches._POOL_LIMIT * len(queries) * 4
