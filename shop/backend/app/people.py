"""D-0085。派单和发起新动作时核对实名资格，历史人员外键仍查本地 users。"""

from uuid import UUID

from sqlalchemy import Column, MetaData, Table, Uuid, and_, select
from sqlalchemy.orm import Session

from app.models import User

# 由统一库维护的只读视图，不加入商城迁移的 metadata。
_ACTIVE = Table("active_shop_users", MetaData(), Column("id", Uuid), schema="unified")
BRIDGE_USERNAME = "itsp-nocodb-bridge"


def active_person(session: Session):
    active = User.active.is_(True)
    if not session.info.get("unified_mode"):
        return active
    bridge = session.info.get("nocodb_bridge_actor_id")
    if bridge is not None:
        active = and_(active, User.id != bridge)
    return and_(active, User.username != BRIDGE_USERNAME, User.id.in_(select(_ACTIVE.c.id)))


def eligible(session: Session, user_id: UUID, *, lock: bool = False) -> bool:
    query = select(User.id).where(User.id == user_id, active_person(session))
    if lock and session.info.get("unified_mode"):
        # 写入前按 PN → 用户的顺序取共享锁，与统一停用对 users 的修改串行。
        query = query.with_for_update(read=True, of=User)
    return session.scalar(query) is not None
