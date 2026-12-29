"""An access record must never contain the original URL or an idempotency key."""

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.http_access import HttpAccessMiddleware, current_request_id
from app.request_diagnostics import RequestDiagnosticsMiddleware

LOGGER = "uvicorn.safe_access"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def capture_access(caplog, monkeypatch):
    # Alembic's fileConfig can disable loggers during DB fixture setup.
    monkeypatch.setattr(logging.getLogger(LOGGER), "disabled", False)
    caplog.set_level(logging.INFO, logger=LOGGER)


def event(caplog):
    [record] = [r for r in caplog.records if r.name == LOGGER]
    assert record.exc_info is None
    assert "sentinel" not in record.getMessage()
    return json.loads(record.getMessage())


def test_access_and_audit_share_gateway_id_without_touching_idempotency_key(caplog):
    app = FastAPI()
    app.add_middleware(RequestDiagnosticsMiddleware, path_prefixes=("/presales",))
    app.add_middleware(HttpAccessMiddleware, service="itsp")
    gateway_id = uuid4().hex
    business_id = str(uuid4())

    @app.post("/presales/{person}")
    async def create(request: Request):
        assert current_request_id.get() == request.state.request_id == gateway_id
        assert request.headers["X-Request-Id"] == business_id
        assert await request.body() == b"sentinel input"
        return {"result": "sentinel output"}

    response = TestClient(app).post(
        "/presales/sentinel-name?sig=sentinel-query",
        content=b"sentinel input",
        headers={
            "X-Correlation-ID": gateway_id,
            "X-Request-Id": business_id,
            "Authorization": "Bearer sentinel-bearer",
            "Cookie": "session=sentinel",
        },
    )
    assert response.headers.get_list("X-Request-ID") == [gateway_id]
    assert response.json() == {"result": "sentinel output"}
    data = event(caplog)
    assert data.pop("duration_ms") >= 0
    assert data == {
        "event": "http_access",
        "service": "itsp",
        "method": "POST",
        "route": "/presales/{person}",
        "status": 200,
        "request_id": gateway_id,
        "outcome": "complete",
    }


@pytest.mark.parametrize("ids", [["sentinel-id"], ["a" * 32, "b" * 32], []])
def test_unmatched_request_discards_path_custom_method_and_untrusted_ids(caplog, ids):
    app = FastAPI()
    app.add_middleware(HttpAccessMiddleware, service="itsp")
    response = TestClient(app).request(
        "sentinel-method", "/sentinel", headers=[("X-Correlation-ID", v) for v in ids]
    )
    data = event(caplog)
    assert data["status"] == response.status_code == 404
    assert data["method"] == "OTHER"
    assert data["route"] == "<unmatched>"
    assert data["request_id"] == response.headers["X-Request-ID"]
    assert data["request_id"] not in ids
    assert UUID(data["request_id"]).version == 4


@pytest.mark.parametrize(
    "error,outcome,status",
    [(ValueError, "error", 500), (asyncio.CancelledError, "cancelled", 499)],
)
def test_propagates_error_and_restores_context_without_sending_response(
    caplog, error, outcome, status
):
    async def fail(scope, receive, send):
        assert current_request_id.get() == scope["state"]["request_id"]
        raise error("sentinel")

    async def run():
        middleware = HttpAccessMiddleware(fail, service="itsp")
        with pytest.raises(error, match="sentinel"):
            await middleware({"type": "http", "method": "GET"}, None, None)
        assert current_request_id.get() is None

    asyncio.run(run())
    data = event(caplog)
    assert (data["outcome"], data["status"]) == (outcome, status)


def test_interrupted_sse_body_passes_through_immediately_and_only_once(caplog):
    sent = []

    async def observe(message):
        sent.append(message)

    async def stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        chunk = {"type": "http.response.body", "body": b"data: sentinel", "more_body": True}
        await send(chunk)
        assert sent[-1] is chunk
        raise RuntimeError("sentinel")

    middleware = HttpAccessMiddleware(stream, service="itsp")
    with pytest.raises(RuntimeError, match="sentinel"):
        asyncio.run(middleware({"type": "http", "method": "GET"}, None, observe))
    assert len(sent) == 2
    data = event(caplog)
    assert (data["status"], data["outcome"]) == (200, "interrupted")


def test_standalone_services_ship_the_same_access_contract():
    source = Path("backend/app/http_access.py")
    assert (ROOT / source).read_text("utf-8") == (ROOT / "shop" / source).read_text("utf-8")


def test_uvicorn_access_log_off_still_emits_one_safe_record():
    # Isolate Uvicorn's real logging handlers from the rest of the tests.
    program = """
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn import Config
from app.http_access import HttpAccessMiddleware

app = FastAPI()
Config(app, access_log=False)
app.add_middleware(HttpAccessMiddleware, service="itsp")
TestClient(app).get("/sentinel?token=sentinel")
"""
    process = subprocess.run(
        [sys.executable, "-c", program],
        cwd=ROOT / "backend",
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    assert process.stderr.count('"event":"http_access"') == 1
    assert "sentinel" not in process.stderr + process.stdout
