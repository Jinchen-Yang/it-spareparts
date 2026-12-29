"""Privacy-safe HTTP telemetry for standalone Uvicorn services."""

import asyncio
import json
import logging
import re
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Uvicorn routes this child logger to stderr even with --no-access-log.
# Its default access formatter would include the raw URL and query string.
_log = logging.getLogger("uvicorn.safe_access")
current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


def _correlation_id(scope: Scope) -> str:
    # Nginx overwrites this header with $request_id. The separate X-Request-Id
    # request header is an idempotency key on some routes and must not be logged.
    ids = [v for k, v in scope.get("headers", ()) if k.lower() == b"x-correlation-id"]
    if len(ids) == 1 and re.fullmatch(rb"[a-f0-9]{32}", ids[0]):
        return ids[0].decode("ascii")
    return uuid4().hex


def _route_template(scope: Scope) -> str:
    # Shop's FastAPI stores the prefix on the inclusion context. Older FastAPI
    # stores the complete template on the route itself. Never use scope["path"].
    included = scope.get("fastapi", {}).get("effective_route_context")
    route = included or scope.get("route")
    return getattr(route, "path_format", None) or getattr(route, "path", "<unmatched>")


class HttpAccessMiddleware:
    """Observe HTTP metadata without reading request bodies or buffering streams."""

    def __init__(self, app: ASGIApp, *, service: str) -> None:
        self.app = app
        self.service = service

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        request_id = _correlation_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        status = None
        outcome = "complete"

        async def observe(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        token = current_request_id.set(request_id)
        try:
            await self.app(scope, receive, observe)
        except asyncio.CancelledError:
            status = status or 499
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "interrupted" if status is not None else "error"
            raise
        finally:
            current_request_id.reset(token)
            method = scope.get("method")
            event = {
                "event": "http_access",
                "service": self.service,
                "method": method if method in _METHODS else "OTHER",
                "route": _route_template(scope),
                "status": status or 500,
                "duration_ms": round((perf_counter() - started) * 1000, 3),
                "request_id": request_id,
                "outcome": outcome,
            }
            _log.info(json.dumps(event, separators=(",", ":")))
