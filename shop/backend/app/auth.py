"""统一入口和独立登录共用商城角色、启停状态及 CSRF 校验。"""

import hashlib
import hmac
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from threading import BoundedSemaphore
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.db import get_session
from app.models import AuthSession, User, now_utc
from app.people import BRIDGE_USERNAME

SESSION_COOKIE = "it_shop_next_session"
UNIFIED_COOKIE = "itsp_shop_sid"
PASSWORD_HASHER = PasswordHasher()
_DUMMY_HASH = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))
# Argon2 每次校验使用约 64 MiB；不存在的用户名也走同样的计算。
# 每个进程最多同时执行两次，满载直接返回 429，不积压等待线程。
_LOGIN_VERIFICATION_SLOTS = BoundedSemaphore(2)
ADMIN_LOCK_KEY = 867042810011
SessionDep = Annotated[Session, Depends(get_session)]


@contextmanager
def login_verification_slot() -> Iterator[None]:
    if not _LOGIN_VERIFICATION_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "登录请求较多，请稍后重试", headers={"Retry-After": "1"})
    try:
        yield
    finally:
        _LOGIN_VERIFICATION_SLOTS.release()


def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_for_token(token: str) -> str:
    return hmac.new(token.encode(), b"it-shop-next:csrf:v1", hashlib.sha256).hexdigest()


@dataclass
class AuthContext:
    user: User
    session: AuthSession | None  # 统一会话只由主站创建和撤销。
    csrf_token: str


def require_standalone(request: Request) -> None:
    if request.app.state.settings.unified_mode:
        raise HTTPException(403, "统一模式下请通过主站登录、退出或管理账号")


def require_auth(request: Request, database: SessionDep) -> AuthContext:
    unified = request.app.state.settings.unified_mode
    token = request.cookies.get(UNIFIED_COOKIE if unified else SESSION_COOKIE, "")
    if not token:
        raise HTTPException(401, "请先登录")
    session = None
    if unified:
        # 每次请求复核实名绑定和会话撤销，不回退到独立会话或按同名账号匹配。
        try:
            user_id = database.scalar(
                text("SELECT unified.shop_principal(:digest)"), {"digest": hash_token(token)}
            )
            user = database.get(User, user_id) if user_id is not None else None
        except SQLAlchemyError:
            raise HTTPException(503, "统一登录暂不可用，请稍后重试") from None
    else:
        session = database.scalar(
            select(AuthSession)
            .where(AuthSession.token_hash == hash_token(token), AuthSession.expires_at > now_utc())
            .options(joinedload(AuthSession.user))
        )
        user = session.user if session else None
    if user is None or not user.active or (
        unified
        and (
            user.id == request.app.state.settings.nocodb_bridge_actor_id
            or user.username == BRIDGE_USERNAME
        )
    ):
        raise HTTPException(401, "登录已失效，请重新登录")
    csrf_token = csrf_for_token(token)
    supplied = request.headers.get("X-CSRF-Token")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if not hmac.compare_digest(csrf_token.encode(), (supplied or "").encode()):
            raise HTTPException(403, "请求校验失败，请刷新后重试")
    elif unified and supplied is not None and request.method in {"GET", "HEAD"}:
        # 已打开的页面可能收到另一标签的登录或改密 Cookie，不能混读两人的数据。
        if not hmac.compare_digest(csrf_token.encode(), supplied.encode()):
            raise HTTPException(401, "登录账号已变化，请重新进入商城")
    return AuthContext(user, session, csrf_token)


AuthDep = Annotated[AuthContext, Depends(require_auth)]


def require_admin(auth: AuthDep) -> AuthContext:
    if auth.user.role != "admin":
        raise HTTPException(403, "需要管理员权限")
    return auth


AdminDep = Annotated[AuthContext, Depends(require_admin)]


def can_view_purchase_prices(user: User) -> bool:
    """历史采购价权限的唯一判断入口：管理员或被明确授权的员工可见。

    会话令牌不缓存角色或权限，require_auth 每个请求重新从数据库加载用户，
    因此授予/撤销在下一个请求立即生效；price_ref 须在 database.rollback()
    使 ORM 过期前调用本函数。
    """
    return user.role == "admin" or user.can_view_purchase


def lock_admin_changes(database: Session, auth: AuthContext | None = None) -> None:
    if auth is not None and auth.session is None:
        raise HTTPException(403, "统一模式下请通过主站管理账号")
    # 最后管理员检查和修改在同一事务串行化，覆盖并发停用、降级和 CLI 初始化。
    database.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADMIN_LOCK_KEY})
    if auth is not None:
        live_session = database.scalar(
            select(AuthSession.id).where(
                AuthSession.id == auth.session.id,
                AuthSession.expires_at > now_utc(),
            )
        )
        database.refresh(auth.user)
        if live_session is None or not auth.user.active or auth.user.role != "admin":
            raise HTTPException(401, "管理员登录已失效，请重新登录")


def revoke_sessions(database: Session, user: User) -> None:
    database.execute(delete(AuthSession).where(AuthSession.user_id == user.id))


def create_session(database: Session, user: User, ttl_seconds: int) -> tuple[str, AuthSession]:
    token = secrets.token_urlsafe(32)
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_token(token),
        expires_at=now_utc() + timedelta(seconds=ttl_seconds),
    )
    database.add(session)
    return token, session


def check_login_password(user: User | None, password: str) -> bool:
    matched = verify_password(user.password_hash if user else _DUMMY_HASH, password)
    return bool(matched and user is not None and user.active)
