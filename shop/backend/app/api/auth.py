"""登录、退出和当前账号。"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, select

from app.auth import (
    PASSWORD_HASHER,
    SESSION_COOKIE,
    AuthDep,
    SessionDep,
    check_login_password,
    create_session,
    csrf_for_token,
    hash_token,
    login_verification_slot,
    require_standalone,
)
from app.models import AuthSession, User, now_utc
from app.schemas import AuthResponse, LoginInput, SessionUser

router = APIRouter(prefix="/auth", tags=["登录"])


@router.post("/login", response_model=AuthResponse, dependencies=[Depends(require_standalone)])
def login(payload: LoginInput, request: Request, response: Response, database: SessionDep):
    # 登录只接受 JSON；拒绝浏览器明确标识的跨站请求，也不开放跨站 CORS。
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请在本系统页面登录")
    with login_verification_slot():
        user = database.scalar(
            select(User).where(User.username == payload.username).with_for_update()
        )
        if not check_login_password(user, payload.password):
            raise HTTPException(401, "账号或密码错误")
        if PASSWORD_HASHER.check_needs_rehash(user.password_hash):
            user.password_hash = PASSWORD_HASHER.hash(payload.password)
    # 同浏览器重新登录时轮换令牌，旧令牌不能再使用。
    previous = request.cookies.get(SESSION_COOKIE)
    if previous:
        database.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(previous)))
    database.execute(delete(AuthSession).where(AuthSession.expires_at <= now_utc()))
    settings = request.app.state.settings
    token, _ = create_session(database, user, settings.session_ttl_seconds)
    database.commit()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.app_env == "production",
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return AuthResponse(
        user=SessionUser.model_validate(user).model_copy(
            update={
                "inventree_enabled": settings.inventree_enabled,
                "inventree_backend": settings.inventree_backend
                if settings.inventree_enabled
                else None,
            }
        ),
        csrf_token=csrf_for_token(token),
    )


@router.get("/me", response_model=AuthResponse)
def me(request: Request, response: Response, auth: AuthDep):
    response.headers["Cache-Control"] = "no-store"
    return AuthResponse(
        user=SessionUser.model_validate(auth.user).model_copy(
            update={
                "inventree_enabled": request.app.state.settings.inventree_enabled,
                "inventree_backend": request.app.state.settings.inventree_backend
                if request.app.state.settings.inventree_enabled
                else None,
            }
        ),
        csrf_token=auth.csrf_token,
    )


@router.post("/logout", status_code=204, dependencies=[Depends(require_standalone)])
def logout(request: Request, response: Response, database: SessionDep, auth: AuthDep):
    database.delete(auth.session)
    database.commit()
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=request.app.state.settings.app_env == "production",
    )
    response.headers["Cache-Control"] = "no-store"
