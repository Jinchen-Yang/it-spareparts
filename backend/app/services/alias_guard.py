"""共用写入屏障：持有 PN 锁后检查；读取可沿合并链解析到主 PN。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PN, PnMergeReservation


def resolve_pn(database: Session, pn_id: UUID) -> PN:
    seen = set()
    while pn_id not in seen and len(seen) < 64:
        seen.add(pn_id)
        pn = database.get(PN, pn_id, populate_existing=True)
        if pn is None:
            raise HTTPException(404, "PN 不存在")
        if pn.merged_into_id is None:
            return pn
        pn_id = pn.merged_into_id
    raise HTTPException(409, "PN 合并链异常，请联系管理员")


def assert_pn_writable(database: Session, pn: PN, *, allow_inactive: bool = False) -> None:
    # 仅导入/历史回填可绕过停用标志；人工合并和预留屏障始终生效。
    if not allow_inactive and not pn.catalog_active:
        raise HTTPException(409, "该编号仅作为下单 PN 保留，请选择实际收到的商品")
    if pn.merged_into_id is not None:
        target = resolve_pn(database, pn.id)
        raise HTTPException(
            409, {"message": "该 PN 已合并，请打开主 PN 操作", "target_pn_id": str(target.id)}
        )
    reservation = database.get(PnMergeReservation, pn.id)
    if reservation is not None:
        raise HTTPException(
            409,
            {
                "message": "该 PN 正在合并，完成或取消后才能修改",
                "merge_id": str(reservation.merge_id),
            },
        )


def lock_writable_pns(database: Session, pn_ids, *, allow_inactive: bool = False) -> list[PN]:
    requested = set(pn_ids)
    rows = database.scalars(
        select(PN)
        .where(PN.id.in_(requested))
        .order_by(PN.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if len(rows) != len(requested):
        raise HTTPException(404, "PN 不存在")
    for pn in rows:
        assert_pn_writable(database, pn, allow_inactive=allow_inactive)
    return list(rows)
