"""同一台设备切换商城用户时，不能把上一位原生用户的操作记在新员工名下。"""

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.nocodb_access import access
from app.config import Settings


def gate(user, *, auth="", cookie="", settings=None):
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=settings or Settings())),
        headers={"x-native-check": "1", "x-native-auth": auth, "x-native-cookie": cookie},
    )
    return access(SimpleNamespace(user=SimpleNamespace(id=user)), request)


def test_native_binding_never_uses_a_shared_or_ambiguous_identity():
    first, second = uuid4(), uuid4()
    for value in (
        "bad=staff",
        f"{first}=",
        f"{first}=alice,{first}=bob",
        f"{first}=alice,{second}=alice",
    ):
        with pytest.raises(ValidationError):
            Settings(nocodb_native_users=value)


def test_ordinary_session_and_independent_mode_do_not_contact_native_service():
    assert gate(uuid4(), auth="demo").status_code == 204
    assert gate(uuid4(), settings=Settings(unified_mode=True)).status_code == 204


def test_native_login_must_belong_to_current_member(monkeypatch):
    first, second = uuid4(), uuid4()
    settings = Settings(unified_mode=True, nocodb_native_users=f"{first}=alice,{second}=bob")
    calls = []

    def check(request):
        assert str(request.url) == "http://shop-collab:8081/api/v1/auth/user/me"
        assert "itsp_shop_sid" not in request.headers.get("cookie", "")
        assert "authorization" not in request.headers
        calls.append(request)
        return httpx.Response(200, json={"id": "alice"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: check(req))
    assert gate(first, settings=settings, auth="alice-token").status_code == 204
    assert gate(first, settings=settings, cookie="alice-token").status_code == 204
    assert len(calls) == 2
    for current, header, cookie in (
        (second, "alice-token", ""),
        (uuid4(), "", "alice-token"),
        (first, "alice-token", "other-token"),
    ):
        with pytest.raises(HTTPException) as rejected:
            gate(current, settings=settings, auth=header, cookie=cookie)
        assert rejected.value.status_code == 403


@pytest.mark.parametrize("result", [None, {}, {"id": "alice", "blocked": True}, "offline"])
def test_native_unavailable_or_unverified_never_grants_access(monkeypatch, result):
    first = uuid4()
    settings = Settings(unified_mode=True, nocodb_native_users=f"{first}=alice")

    def check(self, request):
        if result == "offline":
            raise httpx.ConnectError("test upstream error")
        return httpx.Response(200, json=result)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", check)
    with pytest.raises(HTTPException) as rejected:
        gate(first, auth="native", settings=settings)
    assert rejected.value.status_code == 403
