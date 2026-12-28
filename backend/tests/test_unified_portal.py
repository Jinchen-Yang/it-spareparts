import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import auth, main


def _request(path, header=None):
    return Request({
        "type": "http", "path": path, "route": SimpleNamespace(path=path),
        "headers": [(b"authorization", header)] if header else [],
    })


@pytest.mark.parametrize("enabled", [False, True])
def test_guard_registration_at_startup(enabled):
    # FastAPI 在应用创建时注册依赖。分别启动新解释器，避免重载污染其他测试。
    subprocess.run(
        [sys.executable, "-c", """
import sys
from app import main
installed = any(d.dependency is main._require_itsp_module for d in main.app.router.dependencies)
if installed != (sys.argv[1] == "true"):
    raise RuntimeError("主站业务守卫与启动模式不一致")
""", str(enabled).lower()],
        env={**os.environ, "UNIFIED_MODE": str(enabled).lower()},
        check=True,
        timeout=90,
    )


def test_business_and_service_routes(monkeypatch):
    # 迁移测试可清空 get_settings 缓存。直接替换守卫持有的启动快照。
    monkeypatch.setattr(main, "settings", main.settings.model_copy(
        update={"unified_mode": True, "api_prefix": "/api"},
    ))
    req = _request("/api/sales", b"Bearer shop-only")

    def deny(token):
        assert token == "shop-only"
        raise HTTPException(403, "仅电商")

    monkeypatch.setattr(auth, "verify_request_token", deny)
    for path in ("/api/auth/login", "/api/auth/change-password", "/api/unified/me",
                 "/api/unified/logout", "/health/db", "/api/integrations/pn-master/changes",
                 "/api/integrations/resale/parts/price-reference", "/api/integrations/cycle/requeue"):
        main._require_itsp_module(_request(path))
    with pytest.raises(HTTPException) as exc:
        main._require_itsp_module(req)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        main._require_itsp_module(_request("/api/unified/people"))
    assert exc.value.status_code == 401
    monkeypatch.setattr(main.settings, "unified_mode", False)
    main._require_itsp_module(req)
