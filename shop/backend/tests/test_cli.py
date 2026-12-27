"""首个管理员由显式初始化创建，迁移不塞入默认账号。"""

import pytest
from argon2 import PasswordHasher
from sqlalchemy import func, select

from app.cli import create_admin
from app.models import User
from app.schemas import UserCreate

pytestmark = pytest.mark.postgres


def test_first_admin_initialization_has_no_default_account_and_cannot_repeat(postgres_database):
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0
    payload = UserCreate(
        username="first-admin", password="chosen-password-123", display_name="首个管理员"
    )
    create_admin(postgres_database, payload)
    with postgres_database.sessions() as session:
        user = session.scalar(select(User))
        assert user.username == "first-admin"
        assert user.role == "admin"
        assert user.active is True
        assert PasswordHasher().verify(user.password_hash, payload.password)
    with pytest.raises(ValueError, match="已有有效管理员"):
        create_admin(
            postgres_database,
            UserCreate(username="second-admin", password="another-password", display_name="重复"),
        )
    with postgres_database.sessions() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1
