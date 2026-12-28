"""D-0085。实名绑定和会话共用一套数据库状态，不按用户名猜测商城身份。"""

import hashlib
import secrets
import time
from datetime import datetime, timezone

from fastapi import HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.system import SysUser

COOKIE = "itsp_shop_sid"
RESERVED_NAMES = (
    "boss", "itsp-catalog", "itsp-gallery-integration", "itsp-follow-merge",
    "itsp-nocodb-bridge",
)


def is_personal_account(username: str) -> bool:
    # 保留名（boss 及机器账号）不作为个人账号；内置 admin 已按 D-0085 补充解封。
    return bool(username.strip()) and username.strip().casefold() not in RESERVED_NAMES


def ensure_default_shop_membership(db: Session, user_id: int, *, allow_privileged_bind: bool = True) -> None:
    if db.scalar(text(
        "SELECT to_regprocedure('unified.ensure_default_shop_membership(integer,uuid,boolean)') IS NOT NULL"
    )):
        db.execute(
            text("SELECT unified.ensure_default_shop_membership(:uid, CAST(:bridge AS uuid), :priv)"),
            {"uid": user_id, "bridge": get_settings().nocodb_bridge_actor_id, "priv": allow_privileged_bind},
        )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def register(db: Session, user: SysUser, token: str, expires: int,
             request: Request, response: Response) -> None:
    """调用方持有 sys_user 行锁，令牌、密码与版本一起提交。"""
    if is_personal_account(user.username) and user.is_active and user.deleted_at is None:
        db.execute(
            text("SELECT unified.ensure_default_shop_membership(:uid, CAST(:bridge AS uuid), true)"),
            {"uid": user.id, "bridge": get_settings().nocodb_bridge_actor_id},
        )
    cookie = secrets.token_urlsafe(32)
    db.execute(text("""
        DELETE FROM unified.sessions WHERE expires_at <= statement_timestamp()
           OR (user_id = :uid AND token_version <> :tv)
    """), {"uid": user.id, "tv": user.token_version})
    db.execute(text("""
        INSERT INTO unified.sessions(token_digest, cookie_digest, user_id, token_version, expires_at)
        VALUES (:token, :cookie, :uid, :tv, :expiry)
    """), {"token": digest(token), "cookie": digest(cookie), "uid": user.id,
           "tv": user.token_version, "expiry": datetime.fromtimestamp(expires, timezone.utc)})
    # HTTPS 只认 ASGI 服务端还原的可信来源，不解析客户端伪造的转发头。
    response.set_cookie(COOKIE, cookie, path="/", httponly=True, samesite="lax",
                        secure=request.url.scheme == "https", max_age=max(0, expires - int(time.time())))
    response.headers["Cache-Control"] = "no-store"


def session_access(db: Session, token: str, user: SysUser, cookie: str | None = None) -> dict:
    """同一语句复核当前版本和绑定，防止两次查询间发生授权变化。"""
    row = db.execute(text("""
        SELECT coalesce(m.itsp, true) AS itsp,
               coalesce(m.shop AND NOT m.pending AND d.active, false) AS shop,
               coalesce(m.shop AND NOT m.pending AND d.active AND d.role = 'admin', false) AS shop_admin
        FROM unified.sessions s
        JOIN public.sys_user u ON u.id = s.user_id AND u.token_version = s.token_version
        LEFT JOIN unified.memberships m ON m.user_id = u.id
        LEFT JOIN unified.shop_directory d ON d.id = m.shop_user_id
            AND d.id IS DISTINCT FROM CAST(:bridge AS uuid)
        WHERE s.token_digest = :token AND s.user_id = :uid AND s.token_version = :tv
          AND s.expires_at > statement_timestamp() AND u.is_active AND u.deleted_at IS NULL
          AND u.role = :role AND u.username = :username
          AND (:pair = false OR s.cookie_digest = :cookie)
    """), {"token": digest(token), "uid": user.id, "tv": user.token_version,
           "role": user.role, "username": user.username, "pair": cookie is not None,
           "cookie": digest(cookie or ""),
           "bridge": get_settings().nocodb_bridge_actor_id}).mappings().one_or_none()
    if row is None or not (row.itsp or row.shop):
        raise HTTPException(401, "登录状态已失效，请重新登录")
    named = is_personal_account(user.username)
    return {"id": user.id, "itsp": row.itsp, "shop": row.shop and named,
            "shop_admin": row.shop_admin and named,
            "manage": row.itsp and user.role == "admin" and named}


def membership(db: Session, user_id: int) -> dict:
    row = db.execute(text("""
        SELECT m.itsp, m.shop_user_id, coalesce(m.shop AND NOT m.pending AND d.active, false) AS shop,
               coalesce(m.shop AND NOT m.pending AND d.active AND d.role = 'admin', false) AS shop_admin
        FROM unified.memberships m
        LEFT JOIN unified.shop_directory d ON d.id = m.shop_user_id
        WHERE m.user_id = :uid
    """), {"uid": user_id}).mappings().one_or_none()
    if row is None:
        return {"itsp": True, "shop": False, "shop_admin": False, "shop_user_id": None}
    return dict(row)


def lock_shop_admins(db: Session) -> None:
    # 与商城 app.auth.ADMIN_LOCK_KEY、运维初始化共用一把事务锁。
    db.execute(text("SELECT pg_advisory_xact_lock(867042810011)"))


def guard_shop_admin_removal(db: Session, user_id: int) -> None:
    """调用方先锁定 sys_user。主账号停用、软删除和单模块降级均经过此门。"""
    lock_shop_admins(db)
    admins = db.scalars(text("""
        SELECT u.id FROM public.sys_user u
        JOIN unified.memberships m ON m.user_id = u.id
        JOIN unified.shop_directory d ON d.id = m.shop_user_id
        WHERE u.is_active AND u.deleted_at IS NULL AND m.shop AND NOT m.pending
          AND d.active AND d.role = 'admin'
          AND lower(btrim(u.username)) <> ALL(CAST(:reserved AS text[]))
          AND d.id IS DISTINCT FROM CAST(:bridge AS uuid)
    """), {"reserved": list(RESERVED_NAMES), "bridge": get_settings().nocodb_bridge_actor_id}).all()
    if admins == [user_id]:
        raise HTTPException(409, "必须保留至少一位可登录的商城管理员")


_PEOPLE = """
    SELECT u.id, u.username, u.display_name, u.role, u.is_active, u.token_version AS version,
           coalesce(m.itsp, true) AS itsp, coalesce(m.shop, false) AS shop,
           coalesce(m.pending, false) AS pending, to_jsonb(d) AS shop_user
    FROM public.sys_user u
    LEFT JOIN unified.memberships m ON m.user_id = u.id
    LEFT JOIN unified.shop_directory d ON d.id = m.shop_user_id
    WHERE u.deleted_at IS NULL
"""


def directory(db: Session) -> dict:
    people = db.execute(text(_PEOPLE + " ORDER BY u.id")).mappings().all()
    available = db.execute(text("""
        SELECT d.* FROM unified.shop_directory d
        WHERE d.id IS DISTINCT FROM CAST(:bridge AS uuid) AND NOT EXISTS (
            SELECT 1 FROM unified.memberships m WHERE m.shop_user_id = d.id
        ) ORDER BY d.username
    """), {"bridge": get_settings().nocodb_bridge_actor_id}).mappings().all()
    return {"people": [dict(p) for p in people if is_personal_account(p["username"])],
            "available": [dict(d) for d in available]}


def person(db: Session, user_id: int) -> dict:
    row = db.execute(text(_PEOPLE + " AND u.id = :uid"), {"uid": user_id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "账号不存在或已删除")
    return dict(row)
