"""管理员账号管理；重置、停用、降级即时撤销相关会话。采购价授权写审计。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AdminDep, SessionDep, hash_password, lock_admin_changes, revoke_sessions
from app.models import AuditLog, User
from app.schemas import PasswordReset, UserCreate, UserPage, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["账号"])


def audit_purchase_grant(
    database: Session,
    actor_id: UUID,
    user: User,
    granted: bool,
    *,
    on_create: bool = False,
    reason: str | None = None,
) -> None:
    # 授予/撤销与业务修改同一事务提交；detail 只记账号身份，不含价格数据。
    detail = {"username": user.username, "display_name": user.display_name}
    if on_create:
        detail["on_create"] = True
    if reason:
        detail["reason"] = reason
    database.add(
        AuditLog(
            actor_id=actor_id,
            action="user.purchase_grant" if granted else "user.purchase_revoke",
            entity="user",
            entity_id=user.id,
            detail=detail,
        )
    )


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
    # 管理员恒可见采购价；拒绝给 admin 账号落授权标志，避免降级后休眠标志无声生效。
    if payload.can_view_purchase and payload.role == "admin":
        raise HTTPException(422, "管理员默认可查看采购价，无需单独授权")
    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        role=payload.role,
        active=True,
        can_view_purchase=payload.can_view_purchase,
    )
    database.add(user)
    try:
        # 先 flush 生成 user.id 并触发账号唯一约束，审计与业务修改同事务提交。
        database.flush()
        if payload.can_view_purchase:
            audit_purchase_grant(database, auth.user.id, user, True, on_create=True)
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
    # 与创建同理：目标角色是 admin 时不接受授权，标志只对普通员工有意义。
    if changes.get("can_view_purchase") and new_role == "admin":
        raise HTTPException(422, "管理员默认可查看采购价，无需单独授权")
    granted_before = user.can_view_purchase
    was_admin = user.role == "admin"
    for key, value in changes.items():
        setattr(user, key, value)
    if granted_before and "can_view_purchase" not in changes and (new_role == "admin" or was_admin):
        # 授权标志只对普通员工有意义：提升为目标 admin 或 admin 账号（含降级）的
        # 更新都同事务清除残留标志并恰写一条 revoke，避免降级后无声恢复且缺少审计；
        # 请求显式传 can_view_purchase 时以显式值为准，走下面的常规审计。
        user.can_view_purchase = False
        audit_purchase_grant(
            database,
            auth.user.id,
            user,
            False,
            reason="admin_flag_cleanup" if was_admin else "promoted_to_admin",
        )
    elif "can_view_purchase" in changes and changes["can_view_purchase"] != granted_before:
        audit_purchase_grant(database, auth.user.id, user, changes["can_view_purchase"])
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
