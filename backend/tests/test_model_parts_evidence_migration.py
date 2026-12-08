"""在旧表上构造真实回执形状，核对迁移、归属和可撤销边界。"""

from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from app.db import engine


@pytest.fixture
def legacy(db):
    db.rollback()
    backend = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    command.downgrade(cfg, "d76c5d2b9e04")
    try:
        yield cfg
    finally:
        command.upgrade(cfg, "head")


def _tables(conn):
    meta = sa.MetaData()
    return [sa.Table(name, meta, autoload_with=conn) for name in ("machine_model_member", "machine_model_command")]


def _catalog(conn, *pns):
    model_id = conn.scalar(sa.text("INSERT INTO machine_model (brand, name) VALUES ('H3C', '6900 G3') RETURNING id"))
    part_ids = [
        conn.scalar(sa.text("INSERT INTO dim_part (pn_std) VALUES (:pn) RETURNING id"), {"pn": pn})
        for pn in pns
    ]
    return model_id, part_ids


def _member(model_id, part_id, raw_pns, position, condition, source):
    return dict(model_id=model_id, part_id=part_id, raw_pns=raw_pns, position=position, condition=condition, source=source)


def _view(member):
    return {
        "modelId": str(member["model_id"]), "partId": str(member["part_id"]), "rawPns": member["raw_pns"],
        "position": member["position"], "condition": member["condition"], "source": member["source"],
    }


def _receipt(conn, commands, revision, payload, result, before=None):
    request_id = uuid4()
    conn.execute(commands.insert(), {
        "request_id": request_id, "actor": "迁移验收", "fingerprint": "0" * 64, "revision": revision,
        "action": payload["action"], "command": {**payload, "requestId": str(request_id), "expectedRevision": revision - 1},
        "before": before or {}, "result": {"revision": revision, **result},
    })


def _evidence(conn, part_id):
    return list(conn.execute(sa.text(
        "SELECT raw_pns, position, condition, source, status FROM machine_model_evidence "
        "WHERE part_id = :pid ORDER BY id"
    ), {"pid": part_id}).tuples())


def test_legacy_import_and_resolution_recover_pairs_with_literal_slashes(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (original, canonical) = _catalog(conn, "CARD-A", "CARD-B")
        initial = _member(mid, original, ["CARD-A"], "槽 1", "低配", "手册 A / B")
        final = _member(mid, original, ["CARD-A", "现场号"], "槽 1 / 槽 2 / 6", "低配 / 高配", "手册 A / B / 收货单 / 人工核对")
        conn.execute(members.insert(), final)
        accepted = dict(line=2, rawPn="CARD-A", position="槽 1", condition="低配", source="手册 A / B", candidateIds=[str(original)])
        _receipt(conn, commands, 1, {
            "action": "import", "modelId": str(mid), "rows": [
                {**accepted, "line": 1, "ignore": True, "source": "明确忽略"},
                accepted,
                {**accepted, "line": 3, "source": "重复 PN，旧版跳过"},
                {**accepted, "line": 4, "reviewDecision": "", "source": "未获确认"},
            ],
        }, {"added": 1, "pending": 0, "skipped": 3})
        pending = dict(id="1", modelId=str(mid), rawPn="现场号", position="槽 2 / 6", condition="高配", source="收货单", reason="unknown", candidateIds=[])
        _receipt(conn, commands, 2, {
            "action": "import", "modelId": str(mid), "rows": [
                {**accepted, "source": "同一成员再次导入，也被跳过"},
                dict(line=5, rawPn="现场号", position="槽 2 / 6", condition="高配", source="收货单", candidateIds=[]),
            ],
        }, {"added": 0, "pending": 1, "skipped": 1})
        _receipt(conn, commands, 3, {
            "action": "resolve", "partId": str(original), "pendingId": "1", "source": "人工核对",
        }, {}, {"pending": pending, "member": _view(initial)})
        conn.execute(sa.text("UPDATE dim_part SET status = 'merged', merged_into_id = :target WHERE id = :origin"),
                     {"origin": original, "target": canonical})
        conn.execute(sa.text(
            "INSERT INTO inventory (raw_inventory_id, part_id, pn_std, warehouse, source_qty) "
            "VALUES ('test-stock', :origin, 'CARD-A', '测试', 7)"
        ), {"origin": original})

    command.upgrade(legacy, "head")
    assert sa.inspect(engine).has_table("machine_model_evidence"), "机型备件的每条适用依据必须单独持久化"
    with engine.begin() as conn:
        assert _evidence(conn, original) == [
            (["CARD-A"], "槽 1", "低配", "手册 A / B", "confirmed"),
            (["现场号"], "槽 2 / 6", "高配", "收货单 / 人工核对", "confirmed"),
        ]
        assert not _evidence(conn, canonical)
        assert conn.execute(sa.text("SELECT part_id, source_qty FROM inventory")).one() == (original, 7)
        conn.execute(sa.text("UPDATE dim_part SET status = 'active', merged_into_id = NULL WHERE id = :pid"),
                     {"pid": original})
        assert len(_evidence(conn, original)) == 2
        assert dict(conn.execute(sa.select(members)).mappings().one()) == final

    command.downgrade(legacy, "d76c5d2b9e04")
    with engine.connect() as conn:
        assert dict(conn.execute(sa.select(members)).mappings().one()) == final
        assert conn.scalar(sa.select(sa.func.count()).select_from(commands)) == 3
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert len(_evidence(conn, original)) == 2


def test_removed_originals_and_untraceable_aggregates_stay_separate(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (original, other, partial) = _catalog(conn, "RECREATED", "AMBIGUOUS", "PARTIAL")
        item = _member(mid, original, ["RECREATED"], "槽 3", "", "手册 / 实拍")
        unclear = _member(mid, other, ["编号甲", "编号乙"], "槽 1 / 2", "", "旧册 / 另版")
        old = _member(mid, partial, ["旧甲", "旧乙"], "A / B", "旧配置", "来源？")
        combined = _member(mid, partial, ["旧甲", "旧乙", "已核号"], "A / B / C", "旧配置 / 新配置", "来源？ / 复核")
        conn.execute(members.insert(), [item, unclear, combined])
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="RECREATED", position="槽 3", source="手册 / 实拍", candidateIds=[str(original)])
        ]}, {"added": 1, "pending": 0, "skipped": 0})
        # 操作员曾经移出合并后的展示行，回执内逐条记载了两个原始 ID。
        _receipt(conn, commands, 2, {"action": "remove", "modelId": str(mid), "partId": str(other)},
                 {}, {"members": [_view(item), _view(unclear)]})
        # 本代恰有同样的摘要，无创建回执，不能借上一代的确认结论。
        _receipt(conn, commands, 3, {"action": "resolve", "partId": str(partial), "pendingId": "2", "source": "复核"},
                 {}, {"member": _view(old), "pending": dict(id="2", modelId=str(mid), rawPn="已核号",
                                                            position="C", condition="新配置", source="")})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, original) == [(["RECREATED"], "槽 3", "", "手册 / 实拍", "needs_review")]
        assert _evidence(conn, other) == [(["编号甲", "编号乙"], "槽 1 / 2", "", "旧册 / 另版", "needs_review")]
        assert _evidence(conn, partial) == [
            (["旧甲", "旧乙"], "A / B", "旧配置", "来源？", "needs_review"),
            (["已核号"], "C", "新配置", "复核", "confirmed"),
        ]


def test_complete_single_pn_summary_still_requires_its_own_receipt(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (without_receipt, with_receipt) = _catalog(conn, "SIMPLE-A", "SIMPLE-B")
        old = _member(mid, without_receipt, ["SIMPLE-A"], "槽 1", "标准", "单项清单")
        attested = {**old, "part_id": with_receipt, "raw_pns": ["SIMPLE-B"]}
        conn.execute(members.insert(), [old, attested])
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="SIMPLE-B", position="槽 1", condition="标准", source="单项清单",
                 candidateIds=[str(with_receipt)]),
        ]}, {"added": 1, "pending": 0, "skipped": 0})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, without_receipt) == [(["SIMPLE-A"], "槽 1", "标准", "单项清单", "needs_review")]
        assert _evidence(conn, with_receipt) == [(["SIMPLE-B"], "槽 1", "标准", "单项清单", "confirmed")]


def test_only_original_members_accept_evidence_and_unsafe_downgrade_is_atomic(legacy):
    with engine.begin() as conn:
        members, _ = _tables(conn)
        mid, (original, absent) = _catalog(conn, "CONFIRMED", "NOT-A-MEMBER")
        base = _member(mid, original, ["CONFIRMED"], "电源", "标准", "手册")
        conn.execute(members.insert(), base)
    command.upgrade(legacy, "head")
    table = sa.Table("machine_model_evidence", sa.MetaData(), autoload_with=engine)
    for invalid in (dict(part_id=absent), dict(status="guessed"), dict(raw_pns="CONFIRMED")):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(table.insert(), {**base, "status": "confirmed", **invalid})
    with engine.begin() as conn:
        conn.execute(table.insert(), {**base, "position": "风扇", "status": "confirmed"})
    with pytest.raises(RuntimeError, match="机型适用明细"):
        command.downgrade(legacy, "d76c5d2b9e04")
    with engine.begin() as conn:
        assert len(_evidence(conn, original)) == 2
        conn.execute(members.delete().where(members.c.part_id == original))
        assert not _evidence(conn, original)


def test_a_skipped_line_cannot_certify_an_ambiguous_snapshot(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (original, other) = _catalog(conn, "LEGACY-A", "LEGACY-B")
        first = dict(line=1, rawPn="LEGACY-A", source="手册", candidateIds=[str(original)])
        skipped = {**first, "line": 2, "source": "手册 / 不确定原文"}
        # 现存的一段旧摘要碰巧与同批跳过行相同，真实采纳的行只写了“手册”。
        conn.execute(members.insert(), _member(mid, original, ["LEGACY-A"], "", "", skipped["source"]))
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": [first, skipped]},
                 {"added": 1, "pending": 0, "skipped": 1})
        # 两个可能的新目标，回执只说加了一个，不能替这两个目标分别作证。
        uncertain = dict(line=3, rawPn="LEGACY-B", source="另册 / 原文", candidateIds=[str(other)])
        conn.execute(members.insert(), _member(mid, other, ["LEGACY-B"], "", "", uncertain["source"]))
        _receipt(conn, commands, 2, {"action": "import", "modelId": str(mid), "rows": [
            uncertain, dict(line=4, rawPn="ANOTHER", candidateIds=["1000"]),
        ]}, {"added": 1, "pending": 0, "skipped": 1})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, original) == [(["LEGACY-A"], "", "", skipped["source"], "needs_review")]
        assert _evidence(conn, other) == [(["LEGACY-B"], "", "", uncertain["source"], "needs_review")]


def test_duplicate_candidate_ids_do_not_exclude_a_possible_creation(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (a, b, c) = _catalog(conn, "A", "B", "C")
        # B 在此批导入前已经存在，但缺创建回执。A、B 的当前原文均与提交行相同。
        conn.execute(members.insert(), [
            _member(mid, a, ["A"], "", "", "A 清单"),
            _member(mid, b, ["B"], "", "", "B 清单"),
            _member(mid, c, ["C"], "", "", "C 清单"),
        ])
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="A", source="A 清单", candidateIds=[str(a), str(a)]),
            dict(line=2, rawPn="B", source="B 清单", candidateIds=[str(b)]),
        ]}, {"added": 1, "pending": 0, "skipped": 1})
        _receipt(conn, commands, 2, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="C", source="C 清单", candidateIds=[str(c), str(c)]),
        ]}, {"added": 1, "pending": 0, "skipped": 0})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, a) == [(["A"], "", "", "A 清单", "needs_review")]
        assert _evidence(conn, b) == [(["B"], "", "", "B 清单", "needs_review")]
        assert _evidence(conn, c) == [(["C"], "", "", "C 清单", "confirmed")]


def test_waiting_raw_blocks_import_even_after_master_data_changes(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (a, b) = _catalog(conn, "A", "B")
        conn.execute(sa.text(
            "INSERT INTO machine_model_pending (model_id, raw_key, raw_pn, position, condition, source, "
            "reason, candidate_ids) VALUES (:mid, 'a', 'Ａ', '', '', '现场清单', 'unknown', '[]')"
        ), {"mid": mid})
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="Ａ", source="现场清单", candidateIds=[]),
        ]}, {"added": 0, "pending": 1, "skipped": 0})
        conn.execute(members.insert(), _member(mid, b, ["B"], "", "", "正式清单"))
        _receipt(conn, commands, 2, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="A", candidateIds=[str(a)]),
            dict(line=2, rawPn="B", source="正式清单", candidateIds=[str(b)]),
        ]}, {"added": 1, "pending": 0, "skipped": 1})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, a) == []
        assert _evidence(conn, b) == [(["B"], "", "", "正式清单", "confirmed")]
        assert conn.scalar(sa.text("SELECT raw_pn FROM machine_model_pending")) == "Ａ"


@pytest.mark.parametrize(("prior_owner", "stored_source", "status"), [
    (False, "第一行", "confirmed"),
    (True, "第二行", "confirmed"),
    (True, "第一行", "needs_review"),
])
def test_auto_and_explicit_selection_follow_raw_ownership(legacy, prior_owner, stored_source, status):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, (a, other) = _catalog(conn, "A", "OTHER")
        conn.execute(members.insert(), _member(mid, a, ["A"], "", "", stored_source))
        if prior_owner:
            # A 成为规范 PN 以前，员工曾把现场原号 A 核给别的成员。它在本批后被移出。
            _receipt(conn, commands, 1, {"action": "resolve", "partId": str(other), "source": "现场核实"},
                     {}, {"pending": dict(modelId=str(mid), rawPn="A", source="")})
        _receipt(conn, commands, 2, {"action": "import", "modelId": str(mid), "rows": [
            dict(line=1, rawPn="A", source="第一行", candidateIds=[str(a)]),
            dict(line=2, rawPn="A", source="第二行", candidateIds=[str(a)], partId=str(a)),
        ]}, {"added": 1, "pending": 0, "skipped": 1})
        if prior_owner:
            old = _member(mid, other, ["A"], "", "", "现场核实")
            _receipt(conn, commands, 3, {"action": "remove", "modelId": str(mid), "partId": str(other)},
                     {}, {"members": [_view(old)]})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        assert _evidence(conn, a) == [(["A"], "", "", stored_source, status)]


def test_old_null_defaults_need_an_all_added_receipt(legacy):
    with engine.begin() as conn:
        members, commands = _tables(conn)
        mid, ids = _catalog(conn, "A", "B", "C", "D", "E")
        rows = []
        for line, (pid, raw) in enumerate(zip(ids, "ABCDE"), 1):
            conn.execute(members.insert(), _member(mid, pid, [raw], "前槽", "", f"清单 {raw}"))
            rows.append(dict(line=line, rawPn=raw, position="前槽", condition="", source=f"清单 {raw}",
                             candidateIds=[str(pid)], partId=None, reviewDecision=None, ignore=False))
        # 早期命令把未填写的默认字段也序列化；回执直接证明两行都创建了成员。
        _receipt(conn, commands, 1, {"action": "import", "modelId": str(mid), "rows": rows[:2]},
                 {"added": 2, "pending": 0, "skipped": 0})
        # 混合批只能证明新增一个，不能将 null 行排除后误确认另一条同文的跳过行。
        _receipt(conn, commands, 2, {"action": "import", "modelId": str(mid), "rows": [
            rows[2], {**rows[3], "reviewDecision": "确认纳入"},
        ]}, {"added": 1, "pending": 0, "skipped": 1})
        # 全批新增也得对照原文，不能替后来的无据修改作证。
        _receipt(conn, commands, 3, {"action": "import", "modelId": str(mid), "rows": [
            {**rows[4], "source": "另一份清单"},
        ]}, {"added": 1, "pending": 0, "skipped": 0})
    command.upgrade(legacy, "head")
    with engine.connect() as conn:
        for pid, raw, status in zip(ids, "ABCDE", ["confirmed", "confirmed", "needs_review",
                                                   "needs_review", "needs_review"]):
            assert _evidence(conn, pid) == [([raw], "前槽", "", f"清单 {raw}", status)]
