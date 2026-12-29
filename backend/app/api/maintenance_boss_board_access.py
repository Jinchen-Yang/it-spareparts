"""维保看板的页面资格、项目范围和领用退回表的一致读快照。"""

from typing import Annotated

from fastapi import Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.auth import current_role
from app.db import get_db
from app.security import UserContext, get_current_user_context, require_page
from app.services import maintenance_boss_board as board


def require_board_view(
    ctx: UserContext = Depends(get_current_user_context),
) -> UserContext:
    """page_maintenance_boss（全范围）或 page_maintenance（范围内）任一即可查看。"""
    from app import permissions as perm

    perms = ctx.permissions
    if perms is None:
        perms = perm.template_for(ctx.role)
    safe = perm.runtime_safe(perms)
    if ctx.role == "admin" or safe.get("page_maintenance_boss") or safe.get(
        "page_maintenance"
    ):
        return ctx
    raise HTTPException(status.HTTP_403_FORBIDDEN, "无维保展示板查看权限")


def _allowed_scope(db: Session, ctx: UserContext) -> set[str] | None:
    """None = 全范围。

    M0-B 已于 2026-08-16 改判为**①全部可见**（签署清单 / 增补包 AB-1）：
    展示板的查看权限本身就是勾选名单制——能进这个页面的账号（`page_maintenance`
    或 `page_maintenance_boss`）即视为获授全部项目可见，与既有「老板＋被勾选项目
    经理整套可见」口径一致（REQUIREMENTS #2/#14）。

    2026-08-21（客户反馈「销售只能看到自己的」）：在此恢复收敛，但只对开了
    own_maintenance_projects_only 行键的账号生效——可见集 =
    「我是维保负责人 ∪ 项目销售 = 我的销售名」（maintenance_scope_project_ids）。
    没开键的账号维持 M0-B 全量口径，既有勾选名单行为零变化。
    """
    from app.services import maintenance_project_assignments

    return maintenance_project_assignments.maintenance_scope_project_ids(db, ctx)


def _project_card_scope(db: Session, ctx: UserContext) -> set[str] | None:
    """维保负责人可在卡片墙核对全部项目；其余入口仍沿用本人范围。"""
    if ctx.role == "maintenance_manager":
        return None
    return _allowed_scope(db, ctx)


def _return_sheet_project(
    db: Annotated[Session, Depends(get_db)],
    _auth: Annotated[str, Depends(current_role)],
    _page: Annotated[None, Depends(require_page("page_maintenance"))],
    ctx: Annotated[UserContext, Depends(require_board_view)],
    project_id: str = Path(..., min_length=1, max_length=36),
) -> tuple[Session, UserContext, str]:
    from app.services.maintenance_quantity_review import quantity_review_scope

    # 权限、需求、领用、退回使用同一快照。避免并发改挂、作废或重导时读到半新半旧的数据。
    if not db.in_transaction():
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    allowed = quantity_review_scope(db, ctx)
    if (allowed is not None and project_id not in allowed) or not board.project_exists(db, project_id=project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在或无权查看")
    return db, ctx, project_id


ReturnSheetScope = Annotated[tuple[Session, UserContext, str], Depends(_return_sheet_project)]
