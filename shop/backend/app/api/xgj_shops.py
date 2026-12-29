"""同步闲管家已授权店铺，管理员逐个添加到本地。无远端授权/续费动作。"""

import logging
import time
from hashlib import sha256

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text

from app.auth import AdminDep, AuthDep, SessionDep
from app.models import AuditLog, now_utc
from app.xgj.open_api import OpenApi, OpenApiError
from app.xgj.shops import Shop, shop_rows

router = APIRouter()


class Authorization(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)
    authorize_id: int = Field(gt=0, le=2**63 - 1)
    user_name: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f]+$")
    user_identity: str = Field(min_length=1, max_length=256)
    shop_name: str | None = Field(default=None, max_length=200, pattern=r"^[^\x00]*$")
    is_pro: bool | None = None
    authorize_expires: int = Field(ge=0, le=2**63 - 1)
    valid_end_time: int = Field(ge=0, le=2**63 - 1)
    is_valid: bool


def _list(session, settings):
    default = settings.xgj_open_api_shop.strip()
    items = [
        dict(
            authorize_id=str(row.authorize_id),
            login=row.shop_login,
            name=row.shop_name or row.shop_login,
            is_pro=row.is_pro,
            enabled=row.status == "active",
            valid=(row.valid_until or 0) > time.time(),
            valid_until=row.valid_until,
            default=row.shop_login == default,
            checked_at=row.last_validated_at,
        )
        for row in shop_rows(session)
    ]
    if default and not any(row["default"] for row in items):
        items.insert(
            0,
            dict(
                authorize_id=None,
                login=default,
                name=settings.xgj_open_api_shop_name.strip() or default,
                is_pro=None,
                enabled=True,
                valid=True,
                default=True,
                valid_until=None,
                checked_at=None,
            ),
        )
    return dict(items=items, read_enabled=settings.xgj_open_api_read_enabled)


@router.get("/shops")
def shops(request: Request, response: Response, _auth: AuthDep, session: SessionDep):
    response.headers["Cache-Control"] = "no-store"
    return _list(session, request.app.state.settings)


def _lock(session):
    if not session.scalar(text("SELECT pg_try_advisory_xact_lock(220041, 1)")):
        raise HTTPException(409, "其他管理员正在更新店铺，请刷新后重试")


@router.post("/shops/sync")
def synchronize(request: Request, response: Response, admin: AdminDep):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    default = settings.xgj_open_api_shop.strip()
    if not (
        settings.xgj_open_api_read_enabled
        and default
        and settings.xgj_open_api_app_key.get_secret_value().strip()
        and settings.xgj_open_api_app_secret.get_secret_value().strip()
    ):
        raise HTTPException(503, "请先配置默认店铺并启用闲管家读取")
    checked = now_utc()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        with httpx.Client(
            timeout=settings.xgj_open_api_timeout_seconds, follow_redirects=False
        ) as client:
            data = OpenApi(client, settings).post("user/authorize/list", {})
        raw = data.get("list") if isinstance(data, dict) else None
        if not isinstance(raw, list) or not raw:
            raise OpenApiError()
        entries = [Authorization.model_validate(item) for item in raw]
        if any(
            len({getattr(e, key) for e in entries}) != len(entries)
            for key in ("authorize_id", "user_name", "user_identity")
        ):
            raise OpenApiError()
    except (OpenApiError, ValidationError):
        raise HTTPException(502, "无法确认授权列表，请在闲管家检查店铺和 ERP 权益") from None
    with request.app.state.database.sessions.begin() as session:
        _lock(session)
        rows = {row.authorize_id: row for row in session.scalars(select(Shop).with_for_update())}
        logins = {row.shop_login: row.authorize_id for row in rows.values()}
        if any(row.last_validated_at and row.last_validated_at >= checked for row in rows.values()):
            raise HTTPException(409, "店铺列表已被其他管理员刷新")
        # 默认账号须能核对，凭据换绑后不能把新主体自动接到已有挂牌上。
        if default not in {e.user_name for e in entries} and default not in logins:
            raise HTTPException(409, "未找到配置的默认店铺，请核对应用归属")
        for row in rows.values():
            if row.shop_login:
                row.valid_until = 0
                row.last_validated_at = checked
        for entry in entries:
            row = rows.get(entry.authorize_id)
            login = entry.user_name
            digest = sha256(entry.user_identity.encode()).hexdigest()
            if logins.get(login, entry.authorize_id) != entry.authorize_id or (
                row
                and (
                    row.shop_login not in (None, login) or row.identity_digest not in (None, digest)
                )
            ):
                raise HTTPException(409, "店铺用户名或身份发生变化，请核对原授权和历史挂牌")
            if row is None:
                row = Shop(authorize_id=entry.authorize_id)
                session.add(row)
            if not row.shop_login:
                row.status = "active" if login == default else "disabled"
            row.shop_login = login
            row.identity_digest = digest
            row.shop_name = entry.shop_name or login
            row.is_pro = entry.is_pro
            row.valid_until = (
                min(entry.authorize_expires, entry.valid_end_time) if entry.is_valid else 0
            )
            row.last_validated_at = checked
        session.add(
            AuditLog(
                actor_id=admin.user.id,
                action="xgj_shop_sync",
                entity="xgj_shop",
                entity_id=admin.user.id,
                detail={"count": len(entries)},
            )
        )
        session.flush()
        return _list(session, settings)


@router.post("/shops/{authorize_id}/enable")
def add_shop(authorize_id: int, request: Request, response: Response, admin: AdminDep):
    response.headers["Cache-Control"] = "no-store"
    with request.app.state.database.sessions.begin() as session:
        _lock(session)
        if not 0 < authorize_id < 2**63:
            raise HTTPException(422, "授权编号无效")
        row = session.scalar(
            select(Shop).where(Shop.authorize_id == authorize_id).with_for_update()
        )
        if (
            not row
            or not row.shop_login
            or not row.identity_digest
            or (row.valid_until or 0) <= time.time()
        ):
            raise HTTPException(409, "请先同步有效的店铺授权及 ERP 权益")
        if row.status != "active":
            row.status = "active"
            session.add(
                AuditLog(
                    actor_id=admin.user.id,
                    action="xgj_shop_enable",
                    entity="xgj_shop",
                    entity_id=row.id,
                    detail={"authorize_id": str(authorize_id)},
                )
            )
            session.flush()
        return _list(session, request.app.state.settings)
