"""预计算关停期间仍须归并可见事件，保留版本并使旧项目输入失效。"""

import asyncio
from datetime import date

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.db import engine
from app.services import maintenance_board_store as store, maintenance_board_worker as worker
from tests.boss_board_helpers import make_project

DAY = date(2026, 12, 29)


def _build(db, ids, today):
    return [
        store.SnapshotRow(pid, {"name": name})
        for pid, name in db.execute(text("""
            SELECT project_id, display_name FROM maintenance_project WHERE project_id = ANY(:ids)
        """), {"ids": ids})
    ]


def _change(db, pid):
    db.execute(text("UPDATE maintenance_project SET display_name='changed' WHERE project_id=:pid"),
               {"pid": pid})


def _versions(db):
    return store.read_token(db, today=DAY), store.read_token(db, today=DAY, catalog=True)


def _pending(db):
    return db.scalar(text("SELECT count(*) FROM maintenance_board_event"))


def test_disabled_with_no_new_events_still_forces_next_full_refresh(db):
    projects = [make_project(db, name).project_id for name in ("A", "B")]
    assert store.rebuild(engine, _build, today=DAY) == 2
    versions = _versions(db)
    project_token = store.read_token(db, project_id=projects[0], today=DAY)
    sweep = store.EventCompactor()
    assert sweep.run(engine) == 0
    assert _versions(db) == versions
    assert store.read_token(db, project_id=projects[0], today=DAY) != project_token
    assert store.load_sources(db, DAY) is None
    assert not store.load_rows(db, today=DAY)
    assert not store.load_signals(db, today=DAY, project_ids=projects)
    _change(db, projects[0])
    db.commit()
    dirty = _versions(db)
    assert dirty[0] != versions[0] and dirty[1] == versions[1]
    assert sweep.run(engine) == 1
    assert _pending(db) == 0 and _versions(db) == dirty
    assert store.rebuild(engine, _build, today=DAY) == 2
    assert store.load_rows(db, today=DAY)[projects[0]].payload["name"] == "changed"
    assert _versions(db) == dirty


def test_cold_start_and_repeated_cleanup_do_not_reset_counts_or_lose_late_writers(db):
    pid = make_project(db, "A").project_id
    sweep = store.EventCompactor()
    catalog = store.read_token(db, today=DAY, catalog=True)
    assert sweep.run(engine) >= 1
    assert _pending(db) == 0
    assert store.read_token(db, today=DAY, catalog=True) == catalog
    before = _versions(db)
    with Session(engine) as late:
        _change(late, pid)
        late.execute(text("UPDATE part_alias SET pn_std=pn_std WHERE false"))
        db.execute(text("UPDATE part_pool SET name=name WHERE false"))
        db.commit()
        early = _versions(db)
        assert all(a != b for a, b in zip(before, early))
        assert sweep.run(engine) == 1
        assert _pending(db) == 0 and _versions(db) == early
        late.commit()
    after = _versions(db)
    assert all(a != b for a, b in zip(early, after))
    assert sweep.run(engine) == 2
    assert _pending(db) == 0 and _versions(db) == after
    assert sweep.run(engine) == 0
    assert store.rebuild(engine, _build, today=DAY) == 1
    assert _versions(db) == after


def test_concurrent_build_owns_the_same_lock_and_mixed_workers_yield_to_new_publications(db):
    pid = make_project(db, "A").project_id
    sweep = store.EventCompactor()
    assert sweep.run(engine) >= 1

    def building(tx, ids, today):
        assert sweep.run(engine) is None
        return _build(tx, ids, today)

    assert store.rebuild(engine, building, today=DAY) == 1
    assert sweep.run(engine) == 0
    assert store.load_rows(db, today=DAY)[pid].payload["name"] == "A"
    for _ in range(2):
        _change(db, pid)
        db.commit()
        assert sweep.run(engine) == 0 and _pending(db) == 1
        assert store.rebuild(engine, _build, today=DAY) == 1
    _change(db, pid)
    db.commit()
    assert sweep.run(engine) == 0
    assert sweep.run(engine) == 1
    assert _pending(db) == 0 and not store.load_rows(db, today=DAY)


def test_failed_cleanup_cannot_partially_unpublish_or_consume_events(db):
    a, b = [make_project(db, name).project_id for name in ("A", "B")]
    assert store.rebuild(engine, _build, today=DAY) == 2
    _change(db, a)
    db.commit()
    versions = _versions(db)

    def abort(connection, cursor, statement, *args):
        if statement.startswith("DELETE FROM maintenance_board_event"):
            raise RuntimeError("simulated interruption")

    sweep = store.EventCompactor()
    event.listen(engine, "before_cursor_execute", abort)
    try:
        with pytest.raises(RuntimeError, match="interruption"):
            sweep.run(engine)
    finally:
        event.remove(engine, "before_cursor_execute", abort)
    assert _pending(db) == 1 and _versions(db) == versions
    assert set(store.load_rows(db, today=DAY)) == {b}
    assert sweep.run(engine) == 1


def test_disabled_polling_compacts_without_invoking_the_builder(db, monkeypatch):
    make_project(db)
    assert _pending(db) > 0
    monkeypatch.setattr(worker, "rebuild_once", lambda: pytest.fail("precompute disabled"))

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(worker.watch(stop, interval=0.01, precompute=False))
        try:
            while _pending(db):
                await asyncio.sleep(0.01)
        finally:
            stop.set()
            await task

    asyncio.run(asyncio.wait_for(run(), timeout=5))
    assert store.load_sources(db, DAY) is None
