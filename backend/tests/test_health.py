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
