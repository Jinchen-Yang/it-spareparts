"""库存切换的写入边界。仅在已启用的事务中接受独立仓的余额投影。"""

from collections.abc import Collection
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, SessionTransaction

if TYPE_CHECKING:
    from app.models import SKU

LEGACY_DISABLED = "库存已由独立仓管理。请在仓库按实物办理收发、盘点或纠错。"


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
    if pn_ids:
        from app.warehouse_models import WarehouseBinding

        if session.scalar(
            select(WarehouseBinding.pn_id).where(WarehouseBinding.pn_id.in_(pn_ids)).limit(1)
        ):
            raise HTTPException(409, LEGACY_DISABLED)


def has_warehouse_binding(session: Session, pn_id: UUID) -> bool:
    """切换中或余额已归零的实物商品不能被目录同步当作空壳清除。"""
    from app.warehouse_models import WarehouseBinding

    return session.get(WarehouseBinding, pn_id) is not None


def project_balance(session: Session, sku: "SKU", quantity: int) -> None:
    """在调用方已锁行并 flush 独立仓投影后，核对 0039 触发器更新的缓存。"""
    if not managed(session):
        raise RuntimeError("独立仓库存投影未启用")
    session.refresh(sku, attribute_names=["qty_on_hand", "stock_revision"])
    if sku.qty_on_hand != quantity:
        raise RuntimeError("独立仓余额与商城库存投影不一致，已阻止提交")
