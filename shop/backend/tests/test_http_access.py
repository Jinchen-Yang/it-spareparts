"""Shop access records omit query signatures and idempotency keys."""

import json
import logging
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_shop_uses_safe_access_logger(caplog, monkeypatch):
    logger = logging.getLogger("uvicorn.safe_access")
    monkeypatch.setattr(logger, "disabled", False)
    caplog.set_level(logging.INFO, logger=logger.name)
    gateway_id = uuid4().hex
    app = create_app(Settings(app_env="test"))
    with TestClient(app) as client:
        response = client.get(
            "/api/health?sign=sentinel",
            headers={"X-Correlation-Id": gateway_id, "X-Request-Id": "sentinel"},
        )
    [record] = [r for r in caplog.records if r.name == logger.name]
    assert "sentinel" not in record.getMessage()
    data = json.loads(record.getMessage())
    assert data["service"] == "shop"
    assert data["status"] == response.status_code == 200
    assert data["request_id"] == gateway_id == response.headers["X-Request-ID"]
    assert data["route"] == "/api/health"


def test_shop_standalone_docker_command_suppresses_uvicorn_raw_urls():
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    command = next(
        line[4:] for line in dockerfile.read_text("utf-8").splitlines() if line.startswith("CMD ")
    )
    assert "--no-access-log" in json.loads(command)
