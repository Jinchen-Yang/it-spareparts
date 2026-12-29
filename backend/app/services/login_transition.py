"""D-0088。只在统一入口的登录事务中裁定存量双账号的唯一凭据。"""

from threading import BoundedSemaphore

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.system import SysUser
from app.services.auth_passwords import hash_password
from app.services.unified_identity import is_personal_account

# 与商城原认证器一致。校验槽只占用到验证结束，不等待其他请求释放。
_VERIFIER = PasswordHasher()
_SLOTS = BoundedSemaphore(2)


def _installed(db: Session) -> bool:
    # 独立部署和未执行过停写登记的统一环境保留原登录语义。
    return bool(db.scalar(text(
        "SELECT to_regprocedure('unified.login_candidate(integer)') IS NOT NULL"
    )))


def _verify_shop(encoded: str, password: str) -> bool:
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "登录请求较多，请稍后重试", headers={"Retry-After": "1"})
    try:
        # 仅接受原商城使用的 Argon2id。先限制单次资源消耗，损坏数据不参与选择。
        params = extract_parameters(encoded)
        if (params.type != Type.ID or params.memory_cost > 65536
                or params.time_cost > 3 or params.parallelism > 4):
            return False
        return _VERIFIER.verify(encoded, password)
    except (InvalidHashError, VerificationError, ValueError, OverflowError):
        return False
    finally:
        _SLOTS.release()


def authenticate(db: Session, user: SysUser, password: str, *, main_valid: bool) -> bool:
    """调用方持有主站人员行锁。选择、作废旧会话、新会话登记在同一事务提交。"""
    if (not is_personal_account(user.username) or user.username.strip().casefold() == "admin"
            or not _installed(db)):
        return main_valid
    bridge = get_settings().nocodb_bridge_actor_id
    if bridge is not None and db.scalar(text("""
        SELECT EXISTS (
            SELECT FROM unified.memberships WHERE user_id = :uid AND shop_user_id = :bridge
        )
    """), {"uid": user.id, "bridge": bridge}):
        return main_valid

    candidate = db.scalar(text("SELECT unified.login_candidate(:uid)"), {"uid": user.id})
    if candidate is None:
        return main_valid
    # 两套密码相同时自然保留主站凭据，仍需消费过渡资格。
    if not main_valid and not _verify_shop(candidate, password):
        return False
    source = "main" if main_valid else "shop"
    if not db.scalar(text("SELECT unified.resolve_login(:uid, :source)"),
                     {"uid": user.id, "source": source}):
        # 资格在认证过程中变更时回滚，不能沿用已经过期的裁定。
        raise HTTPException(409, "登录信息已变更，请重新登录")
    if not main_valid:
        user.password_hash = hash_password(password)
    user.token_version = (user.token_version or 0) + 1
    db.flush()
    return True


def notice_pending(db: Session, user_id: int) -> bool:
    return _installed(db) and bool(db.scalar(
        text("SELECT unified.login_notice(:uid)"), {"uid": user_id}
    ))


def acknowledge(db: Session, user_id: int) -> None:
    if _installed(db):
        db.execute(text("SELECT unified.ack_login_notice(:uid)"), {"uid": user_id})
