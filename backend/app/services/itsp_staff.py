"""D-0085。主站新任务的候选和提交校验，不用于筛掉历史经办人。"""

from sqlalchemy import Boolean, Integer, and_, column, exists, select, table
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.system import SysUser

# 仅引用统一库投影，不向业务 Base.metadata 注册跨域表或参与建表。
_memberships = table(
    "memberships", column("user_id", Integer), column("itsp", Boolean), schema="unified",
)


def active_itsp_staff():
    """未绑定的主站账号保留原资格。仅商城人员即使保留主站模板也不能接单。"""
    active = SysUser.is_active.is_(True)
    if not get_settings().unified_mode:
        return active
    shop_only = exists().where(
        _memberships.c.user_id == SysUser.id, _memberships.c.itsp.is_(False),
    ).correlate(SysUser)
    return and_(active, SysUser.deleted_at.is_(None), ~shop_only)


def eligible_after_lock(db: Session, user: SysUser) -> bool:
    """授权变更与指派用同一把 sys_user 行锁，等待结束后用新语句读取成员资格。"""
    if not get_settings().unified_mode:
        return user.is_active
    return db.scalar(select(SysUser.id).where(
        SysUser.id == user.id, active_itsp_staff(),
    )) is not None
