import logging
from unittest.mock import Mock

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db import Database, get_database
from app.main import create_app


def make_app(database):
    application = create_app(Settings(app_env="test"))
    application.dependency_overrides[get_database] = lambda: database
    return application


def test_liveness_does_not_connect_to_database(monkeypatch):
    connect = Mock(side_effect=AssertionError("进程检查不得访问数据库"))
    monkeypatch.setattr(Database, "ping", connect)
    with TestClient(create_app(Settings(app_env="test"))) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    connect.assert_not_called()


def test_readiness_checks_database():
    database = Mock(spec=Database)
    with TestClient(make_app(database)) as client:
        response = client.get("/api/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok"}}
    database.ping.assert_called_once_with()


def test_readiness_returns_503_without_leaking_connection_details(caplog):
    database = Mock(spec=Database)
    database.ping.side_effect = OperationalError(
        "SELECT 1", {}, Exception("postgresql://shop:private-password@private-host/shop")
    )
    with TestClient(make_app(database)) as client:
        response = client.get("/api/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "checks": {"database": "error"}}
    assert "private-password" not in response.text + caplog.text
    assert "private-host" not in response.text + caplog.text


def test_production_disables_api_documentation():
    with TestClient(create_app(Settings(app_env="production"))) as client:
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/openapi.json").status_code == 404


def test_uvicorn_default_logging_config_leaves_root_untouched():
    # 钉住 2026-10-16 第 8 项实测结论的前提：uvicorn 默认 dictConfig 只配置 uvicorn*
    # logger、不配置 root，app/main.py lifespan 里的 logging.basicConfig(level=INFO)
    # 才能装上 root 的 stderr handler，app.* INFO 日志（recognize.timing、
    # inbox.recognize.timing）随之到达 stderr。uvicorn 升级若破坏该契约，此用例先红。
    from uvicorn.config import LOGGING_CONFIG

    assert "root" not in LOGGING_CONFIG
    non_uvicorn = [
        name for name in LOGGING_CONFIG["loggers"] if not name.startswith("uvicorn")
    ]
    assert non_uvicorn == []
    assert "app" not in LOGGING_CONFIG["loggers"]


def test_app_timing_loggers_propagate_to_root():
    # 业务 timing 日志 logger 不得关掉 propagate；否则 root handler 收不到。
    for name in ("app.api.recognize", "app.inbox_worker", "app.worker"):
        assert logging.getLogger(name).propagate is True
