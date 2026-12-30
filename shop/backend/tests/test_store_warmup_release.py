"""统一生产放行前应允许就绪探测，但不允许预热触发店铺回读。"""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.xgj.store import StoreListings


def test_store_warmup_waits_for_unified_release(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "ops/unified/prod/release"))
    import worker_gate

    revision = "ab" * 20
    permit = tmp_path / "enabled"
    monkeypatch.setenv("ITSP_TASK_RELEASE", revision)
    monkeypatch.setattr(worker_gate, "MARKER", permit)
    monkeypatch.setattr(worker_gate, "POLL_SECONDS", 0.01)
    warmed = Event()
    warmup = Mock(side_effect=warmed.set)
    monkeypatch.setattr(StoreListings, "start_background_warmup", warmup)
    settings = Settings(_env_file=None, app_env="production", unified_mode=True)
    app = create_app(settings, database=Mock(), storage=Mock(), vision=Mock(), cloud_images=Mock())
    with TestClient(app) as client:
        assert client.get("/api/ready").status_code == 200
        warmup.assert_not_called()
        permit.write_bytes((revision + "\n").encode())
        assert warmed.wait(timeout=3)
    warmup.assert_called_once()


@pytest.mark.parametrize(("environment", "unified"), [("production", False), ("test", True)])
def test_ungated_modes_preserve_warmup(monkeypatch, environment, unified):
    warmup = Mock()
    monkeypatch.setattr(StoreListings, "start_background_warmup", warmup)
    settings = Settings(_env_file=None, app_env=environment, unified_mode=unified)
    app = create_app(settings, database=Mock(), storage=Mock(), vision=Mock(), cloud_images=Mock())
    with TestClient(app):
        warmup.assert_called_once()
