"""库存切换的写入边界。单库模式按 PN 过渡，已接管商品一律走库房凭证。"""

from collections.abc import Collection
from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, SessionTransaction

if TYPE_CHECKING:
    from app.models import SKU

LEGACY_DISABLED = "该操作受库房管理限制。请在库房按实物办理收发、盘点或纠错。"


def managed(session: Session) -> bool:
    return session.info.get("inventree_enabled", False)


def set_inventory_mode(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    # 事务内设置，连接池复用、回滚或下一笔旧模式事务都不会继承。
    if not transaction.nested and managed(session):
        connection.exec_driver_sql("SET LOCAL shop.inventree = 'on'")


def require_legacy(session: Session, pn_ids: Collection[UUID] = ()) -> None:
    """开关保护所有旧通道。关闭开关也不允许覆盖已接管或仍在绑定的 PN。"""
    if managed(session):
        raise HTTPException(409, LEGACY_DISABLED)
    require_unbound(session, pn_ids)


def accepts_unbound(session: Session) -> bool:
    return not managed(session) or session.info.get("inventree_backend") == "shop"


def require_unbound(session: Session, pn_ids: Collection[UUID] = ()) -> None:
    """仅允许分批接管的业务入口调用。合并、迁移等仍使用 require_legacy。"""
    if not accepts_unbound(session):
        raise HTTPException(409, LEGACY_DISABLED)
    if pn_ids:
        from app.warehouse_models import WarehouseBinding

        if session.scalar(
            select(WarehouseBinding.pn_id).where(WarehouseBinding.pn_id.in_(pn_ids)).limit(1)
        ):
            raise HTTPException(409, LEGACY_DISABLED)


@contextmanager
def post_unbound(session: Session, pn_ids: Collection[UUID]):
    """只在锁定 PN 并确认全批未接管后，短暂开放旧流水和余额写入。

    调用方在这段代码中仅写本批库存，不执行外部回调或提交。保存点会先 flush
    已排队的操作，异常时自动恢复事务局部设置。0039 仍保护所有已接管 PN。
    """
    from app.models import PN

    if not managed(session):
        require_unbound(session, pn_ids)
        yield
        return
    requested = set(pn_ids)
    if not requested or not accepts_unbound(session):
        raise HTTPException(409, LEGACY_DISABLED)
    locked = session.scalars(
        select(PN.id).where(PN.id.in_(requested)).order_by(PN.id).with_for_update()
    ).all()
    if set(locked) != requested:
        raise HTTPException(409, "商品已变更，请重新核对")
    require_unbound(session, locked)
    with session.begin_nested():
        conn = session.connection()
        conn.exec_driver_sql("SET LOCAL shop.inventree = 'unbound'")
        yield
        session.flush()
        conn.exec_driver_sql("SET LOCAL shop.inventree = 'on'")


def has_warehouse_binding(session: Session, pn_id: UUID) -> bool:
    """切换中或余额已归零的实物商品不能被目录同步当作空壳清除。"""
    from app.warehouse_models import WarehouseBinding

    return session.get(WarehouseBinding, pn_id) is not None


def project_balance(session: Session, sku: "SKU", quantity: int) -> None:
    """在调用方已锁行并 flush 库房投影后，核对 0039 触发器更新的缓存。"""
    if not managed(session):
        raise RuntimeError("库房库存投影未启用")
    session.refresh(sku, attribute_names=["qty_on_hand", "stock_revision"])
    if sku.qty_on_hand != quantity:
        raise RuntimeError("库房余额与商城库存投影不一致，已阻止提交")
