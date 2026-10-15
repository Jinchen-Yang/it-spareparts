"""管理员账号管理；重置、停用、降级即时撤销相关会话。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth import AdminDep, SessionDep, hash_password, lock_admin_changes, revoke_sessions
from app.models import User
from app.schemas import PasswordReset, UserCreate, UserPage, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["账号"])


@router.get("", response_model=UserPage)
def list_users(
    database: SessionDep,
    auth: AdminDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    total = database.scalar(select(func.count()).select_from(User))
    users = database.scalars(
        select(User)
        .order_by(User.created_at, User.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return UserPage(items=users, total=total, page=page, page_size=page_size)


@router.post("", response_model=UserResponse, status_code=201)
def create_user(payload: UserCreate, database: SessionDep, auth: AdminDep):
    lock_admin_changes(database, auth)
    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        role=payload.role,
        active=True,
    )
    database.add(user)
    try:
        database.commit()
    except IntegrityError:
        database.rollback()
        raise HTTPException(409, "账号已存在") from None
    return user


def get_user(database, user_id: UUID) -> User:
    user = database.scalar(
        select(User)
        .where(User.id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if user is None:
        raise HTTPException(404, "账号不存在")
    return user


@router.patch("/{user_id}", response_model=UserResponse)
def update_user(user_id: UUID, payload: UserUpdate, database: SessionDep, auth: AdminDep):
    lock_admin_changes(database, auth)
    user = get_user(database, user_id)
    changes = payload.model_dump(exclude_unset=True)
    new_active = changes.get("active", user.active)
    new_role = changes.get("role", user.role)
    if user.active and user.role == "admin" and (not new_active or new_role != "admin"):
        active_admins = database.scalar(
            select(func.count())
            .select_from(User)
            .where(User.active.is_(True), User.role == "admin")
        )
        if active_admins <= 1:
            raise HTTPException(409, "必须保留至少一个有效管理员")
    revoked = (user.active and not new_active) or (user.role == "admin" and new_role != "admin")
    for key, value in changes.items():
        setattr(user, key, value)
    if revoked:
        revoke_sessions(database, user)
    if not new_active:
        from app.agents.manual_requests import cancel_actor_requests

        cancel_actor_requests(database, user.id)
    database.commit()
    return user


@router.post("/{user_id}/reset-password", status_code=204)
def reset_password(user_id: UUID, payload: PasswordReset, database: SessionDep, auth: AdminDep):
    lock_admin_changes(database, auth)
    user = get_user(database, user_id)
    user.password_hash = hash_password(payload.password)
    revoke_sessions(database, user)
    database.commit()
