"""PN 主数据：查看 itsp 主档、改名与 shop 来源别名维护。

开关关闭时统一返回 404「未对接主数据」，与无 link 的表现一致；这样既不改
变旧前端行为，也不暴露未启用的能力。所有写操作先校验当前登录员工，再依赖
itsp 服务密钥；shop 自己的实收 PN（pn_display）不改。
"""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.auth import AuthDep, SessionDep
from app.catalog_import_models import CatalogPartLink
from app.models import PN, AuditLog, now_utc
from app.pn_master_schemas import MasterAliasCreate, MasterRename
from app.services.alias_guard import resolve_pn
from app.services.itsp_pn_master import (
    PnMasterConflict,
    PnMasterRejected,
    PnMasterUnavailable,
    build_pn_master_client,
)
from app.services.pn_master_sync import apply_detail

router = APIRouter(prefix="/pn", tags=["PN 主数据"])


def _settings(request: Request):
    return request.app.state.settings


def _active_link(database, pn_id: UUID) -> CatalogPartLink | None:
    return database.scalar(
        select(CatalogPartLink).where(
            CatalogPartLink.source_namespace == "itsp",
            CatalogPartLink.pn_id == pn_id,
            CatalogPartLink.status == "active",
        )
    )


def _resolved_pn(database, pn_id: UUID) -> PN:
    pn = resolve_pn(database, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    return pn


def _client_or_503(request: Request):
    try:
        return build_pn_master_client(_settings(request))
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据写入未配置") from None


def _link_or_404(database, pn_id: UUID) -> CatalogPartLink:
    link = _active_link(database, pn_id)
    if link is None:
        raise HTTPException(404, "未对接主数据")
    return link


def _require_enabled(request: Request) -> None:
    if not _settings(request).pn_master_write_through:
        raise HTTPException(404, "未对接主数据")


@router.get("/{pn_id}/master")
def get_master(pn_id: UUID, database: SessionDep, auth: AuthDep, request: Request):
    _require_enabled(request)
    pn = _resolved_pn(database, pn_id)
    link = _link_or_404(database, pn.id)
    client = _client_or_503(request)
    try:
        return client.get_part(link.part_id, actor_user=auth.user.username)
    except PnMasterRejected as failure:
        if failure.status == 404:
            raise HTTPException(404, "主数据中不存在该商品") from None
        raise HTTPException(503, "主数据服务暂不可用") from None
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None


@router.post("/{pn_id}/master/rename")
def rename_master(
    pn_id: UUID,
    payload: MasterRename,
    database: SessionDep,
    auth: AuthDep,
    request: Request,
):
    _require_enabled(request)
    pn = _resolved_pn(database, pn_id)
    link = _link_or_404(database, pn.id)
    new_pn_std = payload.new_pn_std.strip()
    if not new_pn_std:
        raise HTTPException(422, "新 PN 不能为空")
    client = _client_or_503(request)
    try:
        result = client.rename_part(
            link.part_id,
            new_pn_std=new_pn_std,
            reason=payload.reason.strip() or "shop 人工改名",
            actor_user=auth.user.username,
            request_id=uuid4(),
        )
    except PnMasterConflict:
        raise HTTPException(409, "主数据已被他人修改，请刷新后重试") from None
    except PnMasterRejected as failure:
        raise HTTPException(409, str(failure) or "主数据改名被拒绝") from None
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None
    old_pn_std = link.pn_std
    detail = None
    try:
        detail = client.get_part(link.part_id, actor_user=auth.user.username)
    except (PnMasterRejected, PnMasterUnavailable):
        # 改名已成功；读取失败不回滚 itsp，下一次同步会补齐完整快照。
        detail = None
    if detail is not None:
        outcome = apply_detail(database, link.part_id, detail, now_utc())
        if outcome == "missing":
            raise HTTPException(409, "主数据映射已变化，请刷新后重试")
    # 无详情时只返回已成功的上游操作回执，不用部分响应改本地镜像。
    # 否则详情读取失败期间的新通知可能被缓存的 link 名称覆盖；下一同步补齐。
    database.add(
        AuditLog(
            actor_id=auth.user.id,
            action="pn.master_rename",
            entity="pn",
            entity_id=pn.id,
            detail={
                "actor": f"shop:{auth.user.username}",
                "part_id": link.part_id,
                "old_pn_std": old_pn_std,
                "new_pn_std": result.get("pn_std", new_pn_std)[:256],
            },
        )
    )
    database.commit()
    if detail is not None:
        return detail
    return {
        "part_id": link.part_id,
        "pn_std": result.get("pn_std", new_pn_std)[:256],
        "version": result.get("version"),
        "stale_snapshot": True,
    }


@router.post("/{pn_id}/master/aliases")
def create_master_alias(
    pn_id: UUID,
    payload: MasterAliasCreate,
    database: SessionDep,
    auth: AuthDep,
    request: Request,
):
    _require_enabled(request)
    pn = _resolved_pn(database, pn_id)
    link = _link_or_404(database, pn.id)
    pn_raw = payload.pn_raw.strip()
    if not pn_raw:
        raise HTTPException(422, "别名不能为空")
    client = _client_or_503(request)
    try:
        result = client.create_alias(
            pn_raw=pn_raw,
            part_id=link.part_id,
            actor_user=auth.user.username,
            request_id=uuid4(),
        )
    except PnMasterRejected as failure:
        if failure.code != "alias_exists":
            raise HTTPException(409, str(failure) or "别名登记被拒绝") from None
        try:
            detail = client.get_part(link.part_id, actor_user=auth.user.username)
        except (PnMasterRejected, PnMasterUnavailable):
            raise HTTPException(409, "别名已存在") from None
        alias = next(
            (item for item in detail.get("aliases") or [] if item.get("pn_raw") == pn_raw),
            None,
        )
        if alias is None or alias.get("part_id") != link.part_id:
            raise HTTPException(409, "该别名已属于其他商品") from None
        database.add(
            AuditLog(
                actor_id=auth.user.id,
                action="pn.master_alias_exists",
                entity="pn",
                entity_id=pn.id,
                detail={"actor": f"shop:{auth.user.username}", "alias_id": alias.get("alias_id")},
            )
        )
        database.commit()
        return {**alias, "already_exists": True}
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None
    database.add(
        AuditLog(
            actor_id=auth.user.id,
            action="pn.master_alias_create",
            entity="pn",
            entity_id=pn.id,
            detail={"actor": f"shop:{auth.user.username}", "pn_raw": pn_raw},
        )
    )
    database.commit()
    return {**result, "already_exists": False}


@router.delete("/{pn_id}/master/aliases/{alias_id}")
def delete_master_alias(
    pn_id: UUID,
    alias_id: int,
    database: SessionDep,
    auth: AuthDep,
    request: Request,
):
    _require_enabled(request)
    pn = _resolved_pn(database, pn_id)
    link = _link_or_404(database, pn.id)
    client = _client_or_503(request)
    try:
        detail = client.get_part(link.part_id, actor_user=auth.user.username)
    except PnMasterRejected as failure:
        if failure.status == 404:
            raise HTTPException(404, "主数据中不存在该商品") from None
        raise HTTPException(503, "主数据服务暂不可用") from None
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None
    alias = next(
        (item for item in detail.get("aliases") or [] if item.get("alias_id") == alias_id),
        None,
    )
    if alias is None or alias.get("part_id") != link.part_id:
        raise HTTPException(404, "别名不存在")
    try:
        client.delete_alias(alias_id, actor_user=auth.user.username, request_id=uuid4())
    except PnMasterRejected as failure:
        raise HTTPException(409, str(failure) or "别名停用被拒绝") from None
    except PnMasterUnavailable as failure:
        raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None
    database.add(
        AuditLog(
            actor_id=auth.user.id,
            action="pn.master_alias_delete",
            entity="pn",
            entity_id=pn.id,
            detail={"actor": f"shop:{auth.user.username}", "alias_id": alias_id},
        )
    )
    database.commit()
    return {"deleted": True, "alias_id": alias_id}
