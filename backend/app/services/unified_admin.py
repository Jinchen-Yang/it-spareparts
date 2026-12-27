"""仅在统一库没有有效主站管理员时初始化实名账号。

UNIFIED_MODE=true uv run python -m app.services.unified_admin --username chen --display-name 陈经理
"""

import argparse
import getpass

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import get_settings
from app.db import SessionLocal
from app.models.system import SysAuditLog, SysUser
from app.services import account_policy
from app.services.unified_identity import RESERVED_NAMES, is_personal_account


def create_admin(db: Session, username: str, display_name: str, password: str) -> None:
    settings = get_settings()
    if not settings.unified_mode:
        raise ValueError("只允许在统一模式下初始化")
    username, display_name = username.strip(), display_name.strip()
    if not is_personal_account(username) or len(username) > 64 or not 1 <= len(display_name) <= 64:
        raise ValueError("请提供独立的实名登录账号和姓名，各不超过 64 个字符")
    if not 12 <= len(password.strip()) <= 128 or password == settings.admin_password:
        raise ValueError("请输入 12 至 128 个字符的独立密码，禁止使用旧共享口令")
    account_policy.lock_active_admin_roster(db)
    if db.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM public.sys_user u
            LEFT JOIN unified.memberships m ON m.user_id = u.id
            WHERE u.role = 'admin' AND u.is_active AND u.deleted_at IS NULL
              AND lower(btrim(u.username)) <> ALL(CAST(:reserved AS text[]))
              AND coalesce(m.itsp, true)
        )
    """), {"reserved": list(RESERVED_NAMES)}):
        raise ValueError("已有有效主站管理员，请登录后使用账号管理")
    if db.scalar(select(SysUser.id).where(SysUser.username == username)) is not None:
        raise ValueError("账号已存在，不可覆盖或提权")
    user = SysUser(username=username, display_name=display_name, role="admin",
                   password_hash=hash_password(password))
    account_policy.set_admin_template(db, user)
    account_policy.dual_write_legacy(user)
    db.add(user)
    db.flush()
    db.add(SysAuditLog(
        entity_type="sys_user", entity_id=user.id, action="unified_bootstrap",
        operated_by="cli:unified_admin", reason="统一入口初始化实名主站管理员",
        after_json={"username": username, "display_name": display_name, "role": "admin"},
    ))


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化统一入口的首位实名主站管理员")
    parser.add_argument("--username", required=True, help="个人登录账号")
    parser.add_argument("--display-name", required=True, help="员工姓名")
    args = parser.parse_args()
    if not get_settings().unified_mode:
        parser.exit(1, "请在统一模式的主站环境内运行。\n")
    password = getpass.getpass("独立初始密码（12 至 128 个字符）：")
    if password != getpass.getpass("再次输入密码："):
        parser.exit(1, "两次密码不一致，未创建账号。\n")
    try:
        with SessionLocal.begin() as db:
            create_admin(db, args.username, args.display_name, password)
    except ValueError as exc:
        parser.exit(1, f"{exc}。\n")
    except IntegrityError:
        parser.exit(1, "账号写入冲突，未创建账号。\n")
    print("已创建实名主站管理员。商城权限须登录后单独授权。")


if __name__ == "__main__":
    main()
