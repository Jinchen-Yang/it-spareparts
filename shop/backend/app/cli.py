"""仅通过交互式密码输入初始化首个管理员，不提供默认账号。"""

import argparse
import getpass

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth import hash_password, lock_admin_changes
from app.config import get_settings
from app.db import Database
from app.models import User
from app.schemas import UserCreate

UNIFIED_MESSAGE = "统一模式下请通过主站管理商城账号"


def create_admin(database: Database, payload: UserCreate) -> None:
    if database.unified_mode:
        raise ValueError(UNIFIED_MESSAGE)
    with database.sessions() as session:
        lock_admin_changes(session)
        if session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.active.is_(True), User.role == "admin")
        ):
            raise ValueError("已有有效管理员，请登录后在账号管理中新增账号")
        session.add(
            User(
                username=payload.username,
                password_hash=hash_password(payload.password),
                display_name=payload.display_name,
                role="admin",
                active=True,
            )
        )
        try:
            session.commit()
        except IntegrityError:
            raise ValueError("该账号名已存在，请选用未使用的账号名") from None


def main() -> None:
    parser = argparse.ArgumentParser(description="PN 图库管理员初始化")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("create-admin", help="交互式初始化首个管理员")
    command.add_argument("--username", required=True, help="登录账号，3 至 64 个字符")
    command.add_argument("--display-name", required=True, help="员工姓名或显示名称")
    args = parser.parse_args()
    settings = get_settings()
    if settings.unified_mode:
        parser.exit(1, f"{UNIFIED_MESSAGE}。\n")
    password = getpass.getpass("管理员密码（8 至 128 个字符）：")
    if password != getpass.getpass("再次输入密码："):
        parser.exit(1, "两次密码不一致，未创建账号。\n")
    try:
        payload = UserCreate(
            username=args.username, password=password, display_name=args.display_name, role="admin"
        )
    except ValidationError:
        parser.exit(1, "输入无效，请检查账号、姓名和密码长度。\n")
    database = Database(settings)
    try:
        create_admin(database, payload)
    except ValueError as error:
        parser.exit(1, f"{error}。\n")
    finally:
        database.dispose()
    print("首个管理员已创建，请通过网页登录。")


if __name__ == "__main__":
    main()
