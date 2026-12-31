"""主站签发令牌、校验身份和按当前账号版本复核授权。"""

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import permissions
from app.config import get_settings
from app.models.system import SysUser
from app.services import unified_identity as unified


def _sign(payload: bytes) -> str:
    sig = hmac.new(get_settings().secret_key.encode(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode().rstrip("=")


def _make_token(role: str, sub: str, name: str | None,
                fallback: bool = False, perms: dict | None = None,
                token_version: int = 0, authn: str | None = None) -> tuple[str, int]:
    exp = int(time.time()) + get_settings().token_ttl_hours * 3600
    payload: dict = {"role": role, "sub": sub, "name": name, "exp": exp, "tv": token_version}
    if get_settings().unified_mode:
        # 同一用户同秒登录也必须产生彼此独立、可单独撤销的会话。
        payload["jti"] = secrets.token_urlsafe(24)
    if perms is not None:
        payload["perms"] = perms
    if authn is not None:
        payload["authn"] = authn
    if fallback:
        # 共享口令回退登录：sub 是用户自报的任意字符串，不是实名身份。
        # 依赖 sub 做归属的功能（如对话会话）必须拒绝此类 token。
        payload["fb"] = True
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    b64 = base64.urlsafe_b64encode(body).decode().rstrip("=")
    return f"{b64}.{_sign(body)}", exp


def verify_token(token: str) -> dict:
    """返回 payload {role, sub, name, exp}；非法/过期抛 401。"""
    try:
        b64, sig = token.split(".", 1)
        body = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
        if not hmac.compare_digest(sig, _sign(body)):
            raise ValueError("bad signature")
        data = json.loads(body)
        if data["exp"] < time.time():
            raise ValueError("expired")
        return data
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效或过期的凭证") from exc


# 兼容旧调用：返回 role 字符串
def _verify_token(token: str) -> str:
    return verify_token(token)["role"]


def verify_token_db(token: str, db: Session, *, allow_shop_only: bool = False,
                    cookie: str | None = None) -> dict:
    """verify_token + 数据库侧吊销校验：实名 token 的 tv 必须等于用户当前 token_version，
    且账号仍 active。改密/停用/改权限会递增 token_version → 旧 token 立即失效（即时踢线）。

    共享口令回退 token(fb=True，无对应实名用户)只验签名/过期，不做吊销校验。
    部署前签发的旧 token 无 tv 字段 → 视作 tv=0，与初值 0 匹配，不会被误踢（平滑升级）。
    """
    data = verify_token(token)
    unified_mode = get_settings().unified_mode
    if unified_mode and (data.get("authn") != "sys_user" or data.get("fb") or not data.get("sub")):
        raise HTTPException(401, "需要实名账号重新登录")
    # 已签发 token 也可能携带历史非法数据权限组合。签名验证后立即失败关闭，
    # 防止它在下次登录前继续通过直接读取 ctx.permissions 的调用方。
    token_has_perms = isinstance(data.get("perms"), dict)
    if token_has_perms:
        data["perms"] = permissions.runtime_safe(data["perms"])
        # Earlier signed admin tokens could contain an unconditional inventory
        # grant. Only a verified named account below can supply its current bit.
        data["perms"][permissions.INVENTORY_ANALYTICS_PAGE] = False
    if data.get("fb"):
        return data
    sub = data.get("sub")
    if sub:
        user = db.scalar(select(SysUser).where(SysUser.username == sub))
        if unified_mode:
            if user is None or user.role != data["role"] or user.deleted_at is not None:
                raise HTTPException(401, "登录状态已失效，请重新登录")
            data["modules"] = unified.session_access(db, token, user, cookie)
            if not allow_shop_only and not data["modules"]["itsp"]:
                raise HTTPException(403, "未开通主站权限")
        if user is not None:
            if not user.is_active:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "账号已停用，请重新登录")
            if int(data.get("tv", 0)) != int(user.token_version or 0):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录状态已失效，请重新登录")
            if not token_has_perms:
                # 部署前旧 JWT 没有 perms。不能按 token 里的 role 模板回退：账号可能
                # 已套自定义职位模板/个别调整。每次验签从 DB 的当前有效图生成，并再做
                # 运行时收紧，既保持旧 token 平滑可用，也不绕过账号真实权限。
                data["perms"] = permissions.runtime_safe(
                    permissions.effective_for_user(user)
                )
            data["perms"][permissions.INVENTORY_ANALYTICS_PAGE] = (
                data.get("authn") == "sys_user" and user.deleted_at is None
                and permissions.inventory_analytics_for_user(user)
            )
    return data
