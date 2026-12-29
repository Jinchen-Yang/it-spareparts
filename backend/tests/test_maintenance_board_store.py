"""D-0087 项目墙共享输入。直接 SQL 和独立事务也必须遵守发布边界。"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import engine
from tests.boss_board_helpers import assign, import_wbdd, insert_import_batch, make_project

DAY = date(2026, 12, 28)
RATIO = Decimal("1.000000000000000000000000000000012345")


def _build(db, ids, today):
    from app.services.maintenance_board_store import SnapshotRow

    assert db.scalar(text("SHOW transaction_isolation")) == "repeatable read"
    return [
        SnapshotRow(pid, {"name": name, "date": today.isoformat()}, True, RATIO)
        for pid, name in db.execute(text(
            "SELECT project_id, display_name FROM maintenance_project WHERE project_id = ANY(:ids)"
        ), {"ids": ids})
    ]


def _rename(db, pid, name="新名"):
    db.execute(text(
        "UPDATE maintenance_project SET display_name=:name WHERE project_id=:id"
    ), {"id": pid, "name": name})


def test_rollback_and_sql_writes_are_atomic(db):
    pid = make_project(db).project_id
    db.execute(text("DELETE FROM maintenance_board_event"))
    db.commit()
    _rename(db, pid)
    count = text("SELECT count(*) FROM maintenance_board_event")
    assert db.scalar(count) > 0
    with Session(engine) as reader:
        assert reader.scalar(count) == 0
    db.rollback()
    assert db.scalar(count) == 0
    _rename(db, pid)
    db.commit()
    assert db.scalar(count) > 0


def test_reverse_commit_order_distinguishes_dirty_tokens_and_late_events(db):
    from app.services import maintenance_board_store as store

    a, b, c = [make_project(db, code).project_id for code in "ABC"]
    assert store.rebuild(engine, _build, today=DAY) == 3
    clean = store.read_token(db, today=DAY)
    assert store.load_signals(db, today=DAY, project_ids=[b]) == {b: (True, RATIO)}
    with Session(engine) as late:
        _rename(late, a)
        _rename(db, b)
        db.commit()
        dirty = store.read_token(db, today=DAY)
        assert dirty != clean
        assert set(store.load_rows(db, today=DAY)) == {a, c}
        late.commit()  # 序号小的事件后提交，max(id) 没变。
        assert store.read_token(db, today=DAY) != dirty
        assert set(store.load_rows(db, today=DAY)) == {c}
    assert store.rebuild(engine, _build, today=DAY) == 2
    with Session(engine) as late:
        _rename(late, a, "迟交")
        _rename(db, b, "早交")
        db.commit()
        assert store.rebuild(engine, _build, today=DAY) == 1
        late.commit()
    assert set(store.load_rows(db, today=DAY)) == {b, c}
    assert store.rebuild(engine, _build, today=DAY) == 1
    assert store.load_rows(db, today=DAY)[a].payload["name"] == "迟交"


def test_failed_build_and_writer_during_build(db):
    from app.services import maintenance_board_store as store

    a, b = [make_project(db, code).project_id for code in "AB"]
    store.rebuild(engine, _build, today=DAY)
    _rename(db, a)
    db.commit()
    token = store.read_token(db, today=DAY)
    with pytest.raises(ValueError):
        store.rebuild(engine, lambda *_: [], today=DAY)
    assert token == store.read_token(db, today=DAY)
    assert set(store.load_rows(db, today=DAY)) == {b}

    def during(tx, ids, day):
        assert ids == [a]
        assert store.rebuild(engine, _build, today=day, force=True) is None
        _rename(db, a, "更新")
        db.commit()
        rows = _build(tx, ids, day)
        assert rows[0].payload["name"] == "新名"
        assert set(store.load_rows(db, today=day)) == {b}
        return rows

    assert store.rebuild(engine, during, today=DAY) == 1
    assert set(store.load_rows(db, today=DAY)) == {b}
    assert store.rebuild(engine, _build, today=DAY) == 1
    assert store.load_rows(db, today=DAY)[a].payload["name"] == "更新"


def test_catalog_token_tracks_visible_changes_across_refresh_and_late_commit(db):
    from app.services import maintenance_board_store as store

    pid = make_project(db).project_id

    def token():
        return store.read_token(db, today=DAY, catalog=True)

    cold = token()
    store.rebuild(engine, _build, today=DAY)
    assert token() == cold
    wall = store.read_token(db, today=DAY)
    with Session(engine) as late:
        late.execute(text("UPDATE part_alias SET pn_std=pn_std WHERE false"))
        _rename(late, pid)
        db.execute(text("UPDATE part_pool SET name=name WHERE false"))
        db.commit()
        pending = token()
        assert pending != cold
        store.rebuild(engine, _build, today=DAY)
        assert token() == pending
        late.commit()
    after = token()
    assert after != pending and store.read_token(db, today=DAY) != wall
    store.rebuild(engine, _build, today=DAY)
    assert token() == after
    _rename(db, pid, "仅项目")
    db.commit()
    assert token() == after
    store.rebuild(engine, _build, today=DAY, force=True)
    assert token() == after


def test_wall_publication_does_not_invalidate_the_same_business_data(db):
    from app.services import maintenance_board_store as store

    a, b = [make_project(db, name).project_id for name in ("alpha", "beta")]
    store.rebuild(engine, _build, today=DAY)
    initial = store.read_token(db, today=DAY)
    with Session(engine) as late:
        _rename(late, b)
        _rename(db, a)
        db.commit()
        current = store.read_token(db, today=DAY)
        assert current != initial
        store.rebuild(engine, _build, today=DAY)
        assert store.read_token(db, today=DAY) == current
        late.commit()
    last = store.read_token(db, today=DAY)
    assert last != current
    store.rebuild(engine, _build, today=DAY)
    assert store.read_token(db, today=DAY) == last


def test_project_versions_cover_both_receipt_targets_and_assignment_change(db, tmp_path):
    from app.services import maintenance_board_store as store

    projects = [make_project(db, name) for name in ("tenant", "owner", "other")]
    (order,) = import_wbdd(db, tmp_path)
    assign(db, order, projects[1])
    a, b, c = [p.project_id for p in projects]

    def versions():
        return [store.read_token(db, today=DAY, project_id=pid) for pid in (a, b, c)]

    assert len(set(versions())) == 1  # 首次发布前均按全局版本。
    store.rebuild(engine, _build, today=DAY)
    v = versions()
    db.execute(text("""
        INSERT INTO maintenance_rkd_return_line
            (rkd_line_id, project_id, source_order_id, source, head_no, source_ref, pn, qty)
        VALUES ('r', :pid, :oid, 'manual', 'h', 'ref', 'PN', 1)
    """), {"pid": a, "oid": order.raw_order_id})
    db.commit()
    w = versions()
    assert v[0] != w[0] and v[1] != w[1] and v[2] == w[2]
    store.rebuild(engine, _build, today=DAY)
    x = versions()
    assert v[0] != x[0] and v[1] != x[1] and v[2] == x[2]
    db.execute(text("""
        UPDATE maintenance_source_order_assignment
        SET is_active=false, archived_by='tester', archived_at=now(), version=version+1
    """))
    assign(db, order, projects[2])
    y = versions()
    assert all(old != new for old, new in zip(x, y))
    store.rebuild(engine, _build, today=DAY)
    z = versions()
    db.execute(text("UPDATE maintenance_rkd_return_line SET qty=2"))
    db.commit()
    final = versions()
    assert final[0] != z[0] and final[1] == z[1] and final[2] != z[2]


def test_clean_missing_stale_and_request_only_changes(db):
    from app.services import maintenance_board_store as store

    a, b = [make_project(db, code).project_id for code in "AB"]
    assert not store.load_rows(db, today=DAY)
    store.rebuild(engine, _build, today=DAY)
    current = store.read_token(db, today=DAY)
    assert store.rebuild(engine, _build, today=DAY) == 0
    assert store.read_token(db, today=DAY) == current
    db.execute(text(
        "INSERT INTO sys_user (username, password_hash, role) VALUES ('viewer', 'x', 'readonly')"
    ))
    db.commit()
    changed = store.read_token(db, today=DAY)
    assert changed != current
    db.execute(text("UPDATE sys_user SET last_login_at=now() WHERE username='viewer'"))
    db.commit()
    assert store.read_token(db, today=DAY) == changed
    assert set(store.load_rows(db, today=DAY)) == {a, b}
    assert store.rebuild(engine, _build, today=DAY) == 0
    db.execute(text("DELETE FROM maintenance_board_snapshot WHERE project_id=:id"), {"id": a})
    db.commit()
    assert set(store.load_rows(db, today=DAY)) == {b}
    assert store.rebuild(engine, _build, today=DAY) == 1
    tomorrow = date(2026, 12, 29)
    assert not store.load_rows(db, today=tomorrow)
    assert store.rebuild(engine, _build, today=tomorrow) == 2
    db.execute(text("TRUNCATE maintenance_project_contract CASCADE"))
    db.commit()
    assert not store.load_rows(db, today=tomorrow)


def test_receipt_uses_current_owner_when_assignment_changed_before_commit(db, tmp_path):
    from app.services import maintenance_board_store as store

    projects = [make_project(db, code) for code in "ABCD"]
    (order,) = import_wbdd(db, tmp_path)
    assign(db, order, projects[0])
    a, b, c, d = [p.project_id for p in projects]
    store.rebuild(engine, _build, today=DAY)
    with Session(engine) as late:
        late.execute(text("""
            INSERT INTO maintenance_rkd_return_line
                (rkd_line_id, project_id, source_order_id, source, head_no, source_ref, pn, qty)
            VALUES ('r', :pid, :oid, 'manual', 'h', 'ref', 'PN', 1)
        """), {"pid": b, "oid": order.raw_order_id})
        db.execute(text("""
            UPDATE maintenance_source_order_assignment
            SET is_active=false, archived_by='tester', archived_at=now(), version=version+1
        """))
        assign(db, order, projects[2])
        assert not store.load_rows(db, today=DAY)
        assert store.rebuild(engine, _build, today=DAY) == 4
        late.commit()
    assert set(store.load_rows(db, today=DAY)) == {a, d}
    assert store.rebuild(engine, _build, today=DAY) == 2
    db.execute(text("UPDATE maintenance_rkd_return_line SET project_id=:pid, source_order_id=NULL"),
               {"pid": a})
    db.commit()
    assert set(store.load_rows(db, today=DAY)) == {d}
    assert store.rebuild(engine, _build, today=DAY) == 3
    db.execute(text("DELETE FROM maintenance_rkd_return_line"))
    db.commit()
    assert set(store.load_rows(db, today=DAY)) == {b, c, d}


def test_expense_move_and_project_delete_only_replace_affected_rows(db):
    from app.services import maintenance_board_store as store

    a, b, c = [make_project(db, code).project_id for code in "ABC"]
    store.rebuild(engine, _build, today=DAY)
    before = db.scalar(text(
        "SELECT xmin::text FROM maintenance_board_snapshot WHERE project_id=:id"
    ), {"id": c})
    db.execute(text("""
        INSERT INTO maintenance_project_expense_attribution
            (expense_id, project_id, expense_ref, expense_date, amount_ex_tax, amount_inc_tax,
             raw_status, status_mapping_state, normalized_status, status_mapping_version)
        VALUES ('exp', :id, 'ref', current_date, 100, 113, 'ok', 'mapped', 'approved', 'v1')
    """), {"id": a})
    db.commit()
    assert store.rebuild(engine, _build, today=DAY) == 1
    db.execute(text("UPDATE maintenance_project_expense_attribution SET project_id=:id"), {"id": b})
    db.commit()
    assert set(store.load_rows(db, today=DAY)) == {c}
    assert store.rebuild(engine, _build, today=DAY) == 2
    db.execute(text("DELETE FROM maintenance_project WHERE project_id=:id"), {"id": a})
    db.commit()
    store.rebuild(engine, _build, today=DAY)
    assert set(store.load_rows(db, today=DAY)) == {b, c}
    assert db.scalar(text(
        "SELECT xmin::text FROM maintenance_board_snapshot WHERE project_id=:id"
    ), {"id": c}) == before


def test_unrelated_imports_and_previews_keep_published_inputs_and_request_token(db):
    from app.services import maintenance_board_store as store

    project = make_project(db).project_id
    store.rebuild(engine, _build, today=DAY)
    before = store.read_token(db, today=DAY)
    preview = insert_import_batch(db, "maint_bulk", "processing")
    db.commit()
    assert store.read_token(db, today=DAY) == before
    insert_import_batch(db, "purchase", "success")
    insert_import_batch(db, "sales", "processing")
    db.execute(text("UPDATE sys_import_batch SET status='failed' WHERE status='processing'"))
    db.execute(text("DELETE FROM sys_import_batch WHERE id=:id"), {"id": preview})
    db.execute(text("UPDATE sys_import_batch SET status='success' WHERE false"))
    db.commit()
    assert store.read_token(db, today=DAY) == before
    assert set(store.load_rows(db, today=DAY)) == {project}
    assert store.rebuild(engine, _build, today=DAY) == 0


def test_successful_sales_batch_uses_old_and_new_eligibility(db):
    from app.services import maintenance_board_store as store

    projects = {make_project(db, code).project_id for code in "AB"}
    store.rebuild(engine, _build, today=DAY)

    def refresh():
        db.commit()
        assert not store.load_rows(db, today=DAY)
        assert store.load_sources(db, DAY) is None
        assert store.rebuild(engine, _build, today=DAY) == len(projects)

    batch = insert_import_batch(db, "sales", "success")
    refresh()
    before = store.read_token(db, today=DAY)
    db.execute(text("UPDATE sys_import_batch SET rows_total=1, status=status WHERE id=:id"),
               {"id": batch})
    db.commit()
    assert store.read_token(db, today=DAY) == before
    for change in ("status='failed'", "status='success'", "file_type='purchase'",
                   "file_type='sales'", "uploaded_at=uploaded_at + interval '1 day'"):
        db.execute(text(f"UPDATE sys_import_batch SET {change} WHERE id=:id"), {"id": batch})
        refresh()
    db.execute(text("DELETE FROM sys_import_batch WHERE id=:id"), {"id": batch})
    refresh()


def test_rule_change_and_midnight_publication_rollback(db, monkeypatch):
    from app.services import maintenance_board_store as store

    a, b = [make_project(db, code).project_id for code in "AB"]
    store.rebuild(engine, _build, today=DAY)
    original = store.read_token(db, today=DAY)
    monkeypatch.setattr(store, "RULES_VERSION", store.RULES_VERSION + 1)
    assert not store.load_signals(db, today=DAY, project_ids=[a, b])
    assert store.read_token(db, today=DAY) != original
    assert store.rebuild(engine, _build, today=DAY) == 2
    _rename(db, a)
    db.commit()
    dirty = store.read_token(db, today=DAY)
    clock = iter((DAY, date(2026, 12, 29)))
    with monkeypatch.context() as patch:
        patch.setattr(store, "business_today", lambda: next(clock))
        with pytest.raises(RuntimeError, match="跨上海业务日"):
            store.rebuild(engine, _build)
    assert dirty == store.read_token(db, today=DAY)
    assert db.scalar(text(
        "SELECT payload->>'name' FROM maintenance_board_snapshot WHERE project_id=:id"
    ), {"id": a}) == "A"
    assert set(store.load_rows(db, today=DAY)) == {b}
    assert store.rebuild(engine, _build, today=DAY) == 1


def test_switching_tombstone_policy_invalidates_published_inputs(db, monkeypatch):
    from app.config import get_settings
    from app.services import maintenance_board_store as store

    make_project(db)
    store.rebuild(engine, _build, today=DAY)
    token = store.read_token(db, today=DAY)
    settings = get_settings()
    monkeypatch.setattr(settings, "maintenance_cutover_enabled", not settings.maintenance_cutover_enabled)
    assert store.read_token(db, today=DAY) != token
    assert not store.load_rows(db, today=DAY)
    assert store.rebuild(engine, _build, today=DAY) == 1


def test_writer_digest_is_bounded_order_independent_and_delimited(db):
    from hashlib import sha256

    from app.services import maintenance_board_store as store

    def token(*writers):
        db.execute(text("DELETE FROM maintenance_board_event"))
        if writers:
            db.execute(text("""
                INSERT INTO maintenance_board_event (writer, scope, target)
                VALUES (:writer, 'project', :target)
            """), [{"writer": writer, "target": str(i)} for i, writer in enumerate(writers)])
        return store.read_token(db, today=DAY)

    empty = token()
    assert empty[-1] == sha256(b"").digest()
    before = token(234, 1, 234)
    assert before[-1] == sha256(b"1,234").digest()
    assert before == token(1, 234)
    assert before != token(12, 34)  # 无分隔符时都拼成 1234。
    assert len(token(*range(1024))[-1]) == 32
    assert token() == empty
