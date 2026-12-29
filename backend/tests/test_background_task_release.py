"""统一生产验证期间 API 可探测，五类后台任务均须等候显式放行。"""

from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from app import background_tasks as jobs
from app import main

REVISION = "ab" * 20


@pytest.mark.parametrize("enabled", [True, False])
def test_unified_tasks_wait_for_release_and_stop_together(monkeypatch, tmp_path, enabled):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ops/unified/prod/release"))
    import worker_gate

    permit = tmp_path / "enabled"
    monkeypatch.setattr(worker_gate, "MARKER", permit)
    monkeypatch.setattr(worker_gate, "POLL_SECONDS", 0.01)
    monkeypatch.setenv("ITSP_TASK_RELEASE", REVISION)
    monkeypatch.setattr(main, "settings", main.settings.model_copy(update={
        "environment": "prod", "unified_mode": True, "maintenance_board_precompute": enabled,
    }))
    started, closed = [], []
    ready = Event()

    class Worker:
        def __init__(self, name):
            self.name = name

        async def start(self):
            started.append(self.name)

        async def close(self):
            closed.append(self.name)

    async def observe(name, stop):
        started.append(name)
        if len(started) == 5:
            ready.set()
        await stop.wait()
        closed.append(name)

    monkeypatch.setattr(jobs, "DeliveryWorker", lambda settings: Worker("catalog"))
    monkeypatch.setattr(jobs, "SellIntentWorker", lambda settings: Worker("cycle"))
    monkeypatch.setattr(jobs, "BatchImportWorker", lambda: Worker("import"))
    monkeypatch.setattr(jobs, "_run_governance_recompute", lambda stop: observe("recompute", stop))
    def board(stop, interval, precompute):
        assert precompute is enabled
        return observe("board", stop)

    monkeypatch.setattr(jobs.maintenance_board_worker, "watch", board)
    permit.write_bytes(b"f" * 40 + b"\n")
    with TestClient(main.app) as client:
        assert client.get("/health/db").status_code == 200
        assert not started
        permit.write_bytes((REVISION + "\n").encode())
        assert ready.wait(timeout=3)
        assert sorted(started) == ["board", "catalog", "cycle", "import", "recompute"]
        assert not closed
    assert sorted(closed) == sorted(started)
