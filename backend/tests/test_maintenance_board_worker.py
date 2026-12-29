"""D-0087. Scheduled maintenance work and the real board read transaction."""
import asyncio

from app.config import get_settings
from tests.boss_board_helpers import boss_client, make_project


def test_worker_recovers_from_build_failure_and_stops(monkeypatch):
    from app.services import maintenance_board_worker as worker

    calls = []
    stop = asyncio.Event()
    def rebuild():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("sensitive source")
        return 2

    async def run():
        task = asyncio.create_task(worker.watch(stop, interval=0.01))
        while len(calls) < 2:
            await asyncio.sleep(0.005)
        stop.set()
        await task

    monkeypatch.setattr(worker, "rebuild_once", rebuild)
    warnings = []
    monkeypatch.setattr(worker._log, "warning", lambda msg, *args: warnings.append(msg % args))
    asyncio.run(asyncio.wait_for(run(), timeout=3))
    assert len(calls) >= 2
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0] and "sensitive source" not in warnings[0]


def test_dashboard_snapshot_is_opt_in_and_starts_before_reading_scope(db, monkeypatch):
    from app.services import maintenance_boss_board as board

    project = make_project(db)
    client = boss_client(db)
    observed = []
    original = board.projects

    def probe(session, **kwargs):
        observed.append((session.info.get("maintenance_snapshot", False),
                         session.connection().get_isolation_level()))
        return original(session, **kwargs)

    monkeypatch.setattr(board, "projects", probe)
    settings = get_settings()
    monkeypatch.setattr(settings, "maintenance_read_acceleration", False, raising=False)
    url = "/api/maintenance/boss-board/projects"
    for on in [False, True]:
        monkeypatch.setattr(settings, "maintenance_board_precompute", on, raising=False)
        assert client.get(url).status_code == 200
        assert client.post(url + "/search", json={"q": project.display_name}).status_code == 200
        assert client.get(url + "/" + project.project_id).status_code == 200
    assert observed == [(False, "READ COMMITTED")] * 3 + [(True, "REPEATABLE READ")] * 3
