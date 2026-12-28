"""PN 主数据身份写操作的共享实现：纯空壳判断、link 改绑、别名登记与系统账号。

清洗（T5）、合并写穿（T7）和 itsp 合并跟随共用这里，避免三套相似逻辑。
本模块只做数据库/上游的原子操作；计数、journal 和 HTTP 映射由调用方负责。
"""

import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.catalog_import_models import CatalogPartLink
from app.models import (
    PN,
    SKU,
    AuditLog,
    Image,
    ImportRow,
    StockTxn,
    User,
    now_utc,
)
from app.services.itsp_pn_master import PnMasterRejected
from app.stock_guard import has_warehouse_binding

SOURCE_NAMESPACE = "itsp"
SYSTEM_USERNAME = "itsp-follow-merge"
SYSTEM_DISPLAY_NAME = "itsp 合并跟随（系统）"


def parse_version(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def is_pure_shell(session: Session, pn: PN) -> bool:
    """纯空壳：好坏库存 0、无 stock_txn、无未删除图片、无入库明细、无人工资料。"""
    if pn.manual_catalog or has_warehouse_binding(session, pn.id):
        return False
    stock = session.scalar(
        select(func.coalesce(func.sum(SKU.qty_on_hand), 0)).where(SKU.pn_id == pn.id)
    )
    if stock:
        return False
    if session.scalar(
        select(StockTxn.id)
        .join(SKU, SKU.id == StockTxn.sku_id)
        .where(SKU.pn_id == pn.id)
        .limit(1)
    ):
        return False
    if session.scalar(
        select(Image.id)
        .where(Image.pn_id == pn.id, Image.status != "deleted")
        .limit(1)
    ):
        return False
    if session.scalar(
        select(ImportRow.id)
        .join(SKU, SKU.id == ImportRow.sku_id)
        .where(SKU.pn_id == pn.id)
        .limit(1)
    ):
        return False
    return True


def system_actor_id(session: Session) -> UUID:
    """返回跟随合并的系统操作账号；同名真实账号绝不能被当作系统账号。

    复用图库集成服务账号的约定：只接受明确停用的普通用户；不存在时以
    ``active=False`` 创建，不能登录，也不出现在可用账号选择里。
    """
    user = session.scalar(select(User).where(User.username == SYSTEM_USERNAME))
    if user is not None:
        if user.active or user.role != "user":
            raise ValueError("跟随合并的系统账号状态异常")
        return user.id
    statement = (
        pg_insert(User)
        .values(
            id=uuid4(),
            username=SYSTEM_USERNAME,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            display_name=SYSTEM_DISPLAY_NAME,
            role="user",
            active=False,
            can_view_purchase=False,
            created_at=now_utc(),
        )
        .on_conflict_do_nothing(index_elements=[User.username])
        .returning(User.id)
    )
    user_id = session.scalar(statement)
    if user_id is None:
        user = session.scalar(select(User).where(User.username == SYSTEM_USERNAME))
        if user is None or user.active or user.role != "user":
            raise ValueError("跟随合并的系统账号初始化失败")
        user_id = user.id
    return user_id


def active_link_for_pn(session: Session, pn_id: UUID, *, lock=False) -> CatalogPartLink | None:
    statement = select(CatalogPartLink).where(
        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
        CatalogPartLink.pn_id == pn_id,
        CatalogPartLink.status == "active",
    )
    if lock:
        statement = statement.with_for_update()
    return session.scalar(statement)


def clear_other_links(
    session: Session,
    pn_id: UUID,
    keep_part_id: int,
    *,
    step: str,
    actor: str,
    unbind_action: str = "pn.cleanse_link_unbind",
) -> list[CatalogPartLink]:
    """同一商品先解绑其他 part；pn_id 部分唯一索引要求先落 NULL 再绑。"""
    others = list(
        session.scalars(
            select(CatalogPartLink).where(
                CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                CatalogPartLink.pn_id == pn_id,
                CatalogPartLink.part_id != keep_part_id,
            )
        )
    )
    for link in others:
        link.pn_id = None
        session.add(
            AuditLog(
                actor_id=None,
                action=unbind_action,
                entity="pn",
                entity_id=pn_id,
                detail={
                    "actor": actor,
                    "step": step,
                    "part_id": link.part_id,
                    "reason": "pn_id 唯一，先解绑旧 link",
                },
            )
        )
    if others:
        session.flush()
    return others


def bind_link(
    session: Session,
    *,
    part_id: int,
    pn: PN,
    pn_std: str,
    version: str | None,
    step: str,
    actor: str,
    bind_action: str = "pn.cleanse_link_bind",
    unbind_action: str = "pn.cleanse_link_unbind",
    request_id_value=None,
) -> tuple[CatalogPartLink, list[CatalogPartLink]]:
    """把 part 的 link 绑定到商品；返回 (link, 被解绑的旧 link 列表)。"""
    others = clear_other_links(
        session,
        pn.id,
        part_id,
        step=step,
        actor=actor,
        unbind_action=unbind_action,
    )
    link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, part_id))
    now = now_utc()
    upstream_at = parse_version(version) or now
    if link is None:
        link = CatalogPartLink(
            source_namespace=SOURCE_NAMESPACE,
            part_id=part_id,
            pn_id=pn.id,
            pn_std=pn_std[:256],
            status="active",
            merged_into_part_id=None,
            upstream_updated_at=upstream_at,
            last_seen_at=now,
        )
        session.add(link)
    else:
        link.pn_id = pn.id
        link.pn_std = pn_std[:256]
        link.status = "active"
        link.merged_into_part_id = None
        link.upstream_updated_at = upstream_at
        link.last_seen_at = now
    session.add(
        AuditLog(
            actor_id=None,
            action=bind_action,
            entity="pn",
            entity_id=pn.id,
            detail={
                "actor": actor,
                "step": step,
                "part_id": part_id,
                "pn_std": pn_std,
                "request_id": str(request_id_value) if request_id_value else None,
            },
        )
    )
    return link, others


def mirror_link_merged(session: Session, link: CatalogPartLink, target_part_id: int) -> bool:
    """把源 link 镜像为 merged；重复调用无副作用。"""
    if link.status == "merged" and link.merged_into_part_id == target_part_id:
        return False
    link.status = "merged"
    link.merged_into_part_id = target_part_id
    link.last_seen_at = now_utc()
    return True


def ensure_alias(
    provider,
    part_id: int,
    pn_raw: str,
    *,
    actor_user: str,
    request_id,
    detail: dict | None = None,
) -> str:
    """登记 shop 写法别名；返回 created / exists / conflict。"""
    if detail is not None:
        for alias in detail.get("aliases") or []:
            if alias.get("pn_raw") == pn_raw:
                return "exists" if alias.get("part_id") == part_id else "conflict"
    try:
        provider.create_alias(
            pn_raw=pn_raw,
            part_id=part_id,
            actor_user=actor_user,
            request_id=request_id,
        )
    except PnMasterRejected as failure:
        if failure.code != "alias_exists":
            raise
        return "exists" if failure.detail.get("part_id") == part_id else "conflict"
    return "created"
