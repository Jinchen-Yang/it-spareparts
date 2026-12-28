"""账号、职位模板与统一初始化共用的管理员和权限快照规则。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import permissions
from app.models.system import SysRoleTemplate, SysUser


def lock_active_admin_roster(db: Session) -> None:
    """初始化与停用、删除、降级共用事务锁，避免各自锁住不同的账号后同时改动名册。"""
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended("accounts:active-admin-roster", 0)
            )
        )
    )


def set_admin_template(db: Session, user: SysUser, overrides: dict | None = None) -> None:
    """创建或提升管理员时写入模板快照。高风险操作和 Beta 白名单仍各自管理。"""
    tpl = db.scalar(select(SysRoleTemplate).where(SysRoleTemplate.code == "admin"))
    user.role = "admin"
    user.template_code, user.template_version = "admin", (tpl.version if tpl else 1)
    page = permissions.INVENTORY_ANALYTICS_PAGE
    user.template_perms = (
        permissions.normalize(tpl.permissions)
        if tpl else permissions.admin_account_defaults()
    )
    # 旧模板可能缺少新增的库存分析默认值，仅对有效的模板对象补默认值。
    if tpl and isinstance(tpl.permissions, dict) and page not in tpl.permissions:
        user.template_perms[page] = True
    given = permissions.sanitize(overrides)
    user.perm_overrides = (
        {page: given[page]} if page in given and given[page] != user.template_perms[page] else None
    )


def dual_write_legacy(user: SysUser) -> None:
    """完整有效权限图双写到旧列，保证回滚后仍可读取相同权限。"""
    user.permissions = permissions.effective_for_user(user)
