"""跟随 itsp 合并墓碑：PA（link A）与 PB（link B）按 shop 现有合并服务并入。

开关 ``PN_MASTER_FOLLOW_MERGES`` 关闭时由同步任务保持原有“只计数”。
无法自动处理的方向写入 ``pn_master_merge_conflict``，同一方向重复出现只刷新
最后发现时间，不重复合并或改绑。
"""

import logging

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.catalog_import_models import CatalogPartLink
from app.models import PN, AliasMerge, AuditLog, now_utc
from app.pn_master_models import PnMasterMergeConflict
from app.services import alias_merges
from app.services.catalog_import import resolve_merge_conflicts
from app.services.itsp_pn_master import PnMasterRejected, PnMasterUnavailable
from app.services.pn_master_identity import (
    SOURCE_NAMESPACE,
    bind_link,
    is_pure_shell,
    mirror_link_merged,
    system_actor_id,
)

logger = logging.getLogger(__name__)
ACTOR = "itsp-follow-merge"


def _valid(pn: PN | None) -> bool:
    return pn is not None and pn.catalog_active and pn.merged_into_id is None


def _existing_merge(sessions, pa_id, pb_id) -> AliasMerge | None:
    """PA→PB 的进行中或已完成 shop 合并任务；失败/取消不算已处理。"""
    with sessions() as session:
        return session.scalar(
            select(AliasMerge)
            .where(
                AliasMerge.source_pn_id == pa_id,
                AliasMerge.target_pn_id == pb_id,
                AliasMerge.status.in_(("queued", "running", "applied")),
            )
            .order_by(AliasMerge.created_at.desc())
            .limit(1)
        )


def _resolve_import_conflicts(sessions, part_id: int) -> None:
    with sessions.begin() as session:
        resolve_merge_conflicts(session, int(part_id), now_utc())


def record_conflict(
    sessions,
    *,
    source_part_id: int,
    target_part_id: int,
    kind: str,
    pn_id=None,
    detail: dict | None = None,
) -> None:
    now = now_utc()
    statement = (
        pg_insert(PnMasterMergeConflict)
        .values(
            source_part_id=int(source_part_id),
            target_part_id=int(target_part_id),
            pn_id=pn_id,
            kind=kind,
            detail=detail or {},
            status="open",
            first_seen_at=now,
            last_seen_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_pn_master_merge_conflict_direction",
            set_={
                "pn_id": pn_id,
                "kind": kind,
                "detail": detail or {},
                "status": "open",
                "last_seen_at": now,
            },
        )
    )
    with sessions.begin() as session:
        session.execute(statement)


def _resolve_conflict(sessions, source_part_id: int, target_part_id: int) -> None:
    with sessions.begin() as session:
        session.execute(
            update(PnMasterMergeConflict)
            .where(
                PnMasterMergeConflict.source_part_id == int(source_part_id),
                PnMasterMergeConflict.target_part_id == int(target_part_id),
                PnMasterMergeConflict.status == "open",
            )
            .values(status="resolved", last_seen_at=now_utc())
        )


def _read_links(session: Session, source_part_id: int, target_part_id: int):
    link_a = session.get(CatalogPartLink, (SOURCE_NAMESPACE, int(source_part_id)))
    link_b = session.get(CatalogPartLink, (SOURCE_NAMESPACE, int(target_part_id)))
    pa = session.get(PN, link_a.pn_id) if link_a is not None and link_a.pn_id else None
    pb = session.get(PN, link_b.pn_id) if link_b is not None and link_b.pn_id else None
    return link_a, link_b, pa, pb


def _audit(session: Session, *, pn_id, action: str, detail: dict, actor_id=None) -> None:
    session.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            entity="pn",
            entity_id=pn_id,
            detail={"actor": ACTOR, **detail},
        )
    )


def _mirror_and_audit(sessions, *, source_part_id: int, target_part_id: int, pn_id) -> None:
    with sessions.begin() as session:
        link = session.get(
            CatalogPartLink, (SOURCE_NAMESPACE, int(source_part_id)), with_for_update=True
        )
        if link is None:
            return
        changed = mirror_link_merged(session, link, int(target_part_id))
        if changed:
            _audit(
                session,
                pn_id=pn_id,
                action="pn.itsp_follow_link_merge",
                detail={
                    "source_part_id": int(source_part_id),
                    "target_part_id": int(target_part_id),
                },
            )


def _rebind(
    sessions,
    *,
    source_part_id: int,
    target_part_id: int,
    pn_std: str,
    version: str | None,
) -> str:
    """把 B 的 link 改绑到 PA；B 若是纯空壳则停用。返回 rebound/already/conflict。"""
    with sessions.begin() as session:
        link_a, link_b, pa, pb = _read_links(session, source_part_id, target_part_id)
        if link_a is None:
            return "skipped"
        if (
            link_a.status not in {"active", "merged"}
            or pa is None
            or not _valid(pa)
            or pa.merged_into_id is not None
        ):
            return "conflict"
        shell = pb if pb is not None and is_pure_shell(session, pb) else None
        if link_b is not None and link_b.pn_id is not None and pb is not None and shell is None:
            return "conflict"
        if link_b is not None and link_b.pn_id is not None and pb is None:
            return "conflict"
        if shell is not None:
            link_b.pn_id = None
            shell.catalog_active = False
            _audit(
                session,
                pn_id=pa.id,
                action="pn.itsp_follow_deactivate_shell",
                detail={"part_id": int(target_part_id), "shell_pn_id": str(shell.id)},
            )
            session.flush()
        bind_link(
            session,
            part_id=int(target_part_id),
            pn=pa,
            pn_std=pn_std,
            version=version,
            step="follow",
            actor=ACTOR,
            bind_action="pn.itsp_link_bind",
            unbind_action="pn.itsp_link_unbind",
            request_id_value=f"{source_part_id}->{target_part_id}",
        )
        mirror_link_merged(session, link_a, int(target_part_id))
        _audit(
            session,
            pn_id=pa.id,
            action="pn.itsp_follow_rebind",
            detail={
                "source_part_id": int(source_part_id),
                "target_part_id": int(target_part_id),
                "shell_pn_id": str(shell.id) if shell is not None else None,
            },
        )
    return "rebound"


def _both_products(sessions, *, pa: PN, pb: PN, source_part_id: int, target_part_id: int) -> str:
    with sessions.begin() as session:
        actor_id = system_actor_id(session)
    try:
        with sessions() as database:
            merge = alias_merges.queue_follow_merge(
                database,
                source_id=pa.id,
                target_id=pb.id,
                actor_id=actor_id,
            )
    except Exception as failure:  # HTTPException / 合并前置条件不满足
        logger.warning(
            "itsp 合并跟随未创建 shop 合并 A=%s B=%s 类别=%s",
            source_part_id,
            target_part_id,
            type(failure).__name__,
        )
        record_conflict(
            sessions,
            source_part_id=source_part_id,
            target_part_id=target_part_id,
            kind="merge_not_started",
            pn_id=pa.id,
            detail={"error": type(failure).__name__},
        )
        return "conflict"
    if merge.status == "failed":
        with sessions() as database:
            merge = alias_merges.change_merge_state(database, merge.id, actor_id, cancel=False)
    if merge.status == "cancelled":
        record_conflict(
            sessions,
            source_part_id=source_part_id,
            target_part_id=target_part_id,
            kind="merge_cancelled",
            pn_id=pa.id,
            detail={"merge_id": str(merge.id)},
        )
        return "conflict"
    with sessions.begin() as session:
        _audit(
            session,
            pn_id=pa.id,
            action="pn.itsp_follow_merge",
            actor_id=actor_id,
            detail={
                "merge_id": str(merge.id),
                "source_part_id": int(source_part_id),
                "target_part_id": int(target_part_id),
                "source_pn_id": str(pa.id),
                "target_pn_id": str(pb.id),
            },
        )
    _mirror_and_audit(
        sessions,
        source_part_id=source_part_id,
        target_part_id=target_part_id,
        pn_id=pa.id,
    )
    return "merged"


def follow_merge(
    sessions,
    settings,
    provider,
    *,
    source_part_id: int,
    target_part_id: int,
    actor_user: str,
) -> str:
    """处理一个 itsp 墓碑；返回 merged/rebound/conflict/already/skipped。"""
    source_part_id, target_part_id = int(source_part_id), int(target_part_id)
    if source_part_id == target_part_id:
        record_conflict(
            sessions,
            source_part_id=source_part_id,
            target_part_id=target_part_id,
            kind="self_merge",
        )
        return "conflict"
    with sessions() as session:
        link_a, link_b, pa, pb = _read_links(session, source_part_id, target_part_id)
        if link_a is None or link_a.pn_id is None or pa is None:
            return "skipped"
        if link_a.status not in {"active", "merged"}:
            return "skipped"
        if pa.merged_into_id is not None:
            if pb is not None and pa.merged_into_id == pb.id:
                _resolve_conflict(sessions, source_part_id, target_part_id)
                _resolve_import_conflicts(sessions, source_part_id)
                return "already"
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="source_merged_elsewhere",
                pn_id=pa.id,
                detail={"merged_into_pn_id": str(pa.merged_into_id)},
            )
            return "conflict"
        if not _valid(pa):
            # 目录导入可能先处理了同一墓碑：纯空壳 PA 已下架、源 link 已
            # 镜像 merged。此时终态已经正确，不能误报 source_not_active。
            if (
                link_a.status == "merged"
                and link_a.merged_into_part_id == target_part_id
                and pa.merged_into_id is None
                and not pa.catalog_active
                and is_pure_shell(session, pa)
            ):
                _resolve_conflict(sessions, source_part_id, target_part_id)
                _resolve_import_conflicts(sessions, source_part_id)
                return "already"
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="source_not_active",
                pn_id=pa.id,
            )
            return "conflict"
        if pb is not None and _existing_merge(sessions, pa.id, pb.id) is not None:
            _resolve_conflict(sessions, source_part_id, target_part_id)
            _resolve_import_conflicts(sessions, source_part_id)
            return "already"
        if (
            link_b is not None
            and link_b.status == "active"
            and link_b.pn_id is not None
            and pb is not None
            and pb.id != pa.id
            and _valid(pb)
            and not is_pure_shell(session, pb)
        ):
            both = True
        elif link_b is None or link_b.pn_id is None or (
            pb is not None and is_pure_shell(session, pb)
        ):
            both = False
        else:
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="target_bound",
                pn_id=pa.id,
                detail={
                    "target_pn_id": str(pb.id) if pb is not None else None,
                    "target_link_status": link_b.status if link_b is not None else None,
                },
            )
            return "conflict"
        pn_std = link_b.pn_std if link_b is not None and link_b.pn_std else ""
        version = (
            link_b.upstream_updated_at.isoformat()
            if link_b is not None and link_b.upstream_updated_at
            else None
        )

    if both:
        outcome = _both_products(
            sessions,
            pa=pa,
            pb=pb,
            source_part_id=source_part_id,
            target_part_id=target_part_id,
        )
        if outcome in {"merged", "already"}:
            _resolve_conflict(sessions, source_part_id, target_part_id)
            _resolve_import_conflicts(sessions, source_part_id)
        return outcome

    if not pn_std:
        try:
            detail = provider.get_part(target_part_id, actor_user=actor_user)
        except (PnMasterRejected, PnMasterUnavailable) as failure:
            logger.warning(
                "itsp 合并跟随缺少目标主档 A=%s B=%s 原因=%s",
                source_part_id,
                target_part_id,
                type(failure).__name__,
            )
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="target_detail_unavailable",
                pn_id=pa.id,
            )
            return "conflict"
        if detail.get("status") != "active":
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="target_not_active",
                pn_id=pa.id,
            )
            return "conflict"
        pn_std = detail.get("pn_std") or ""
        version = detail.get("version") or version
        if not pn_std:
            record_conflict(
                sessions,
                source_part_id=source_part_id,
                target_part_id=target_part_id,
                kind="target_detail_unavailable",
                pn_id=pa.id,
            )
            return "conflict"

    outcome = _rebind(
        sessions,
        source_part_id=source_part_id,
        target_part_id=target_part_id,
        pn_std=pn_std,
        version=version,
    )
    if outcome == "conflict":
        record_conflict(
            sessions,
            source_part_id=source_part_id,
            target_part_id=target_part_id,
            kind="rebind_rejected",
            pn_id=pa.id,
        )
    elif outcome in {"rebound", "already"}:
        _resolve_conflict(sessions, source_part_id, target_part_id)
        _resolve_import_conflicts(sessions, source_part_id)
    return outcome
