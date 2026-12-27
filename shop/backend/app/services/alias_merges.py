"""两阶段 PN 合并：固定快照、云内复制、最后原子发布图库和数量账。"""

import hashlib
import json
import logging
from collections import defaultdict
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from fastapi import HTTPException
from sqlalchemy import and_, delete, or_, select, text, update
from sqlalchemy.orm import Session

from app.ai_image_recovery_models import AiImageRecovery
from app.alias_schemas import MergeCreate, MergePreview, MergeResponse
from app.inbox_models import ImageInbox
from app.inventory_schemas import MAX_QUANTITY
from app.models import (
    PN,
    SKU,
    AgentJob,
    AliasMerge,
    AuditLog,
    Image,
    ImportRow,
    PnMergeReservation,
    ResumableUpload,
    StockTxn,
    UploadIntent,
    UploadSession,
    User,
    now_utc,
)
from app.services.alias_guard import assert_pn_writable
from app.services.catalog import refresh_catalog
from app.services.cloud_images import CloudImages
from app.services.cloud_service import CloudPaused
from app.services.gallery import finish_change, gallery_images
from app.services.image_names import image_filename
from app.services.itsp_pn_master import (
    PnMasterRejected,
    PnMasterUnavailable,
    build_pn_master_client,
)
from app.services.pn_master_identity import (
    SYSTEM_USERNAME,
    active_link_for_pn,
    bind_link,
    ensure_alias,
    mirror_link_merged,
)
from app.services.queue import enqueue_thumbnail
from app.services.storage import Storage
from app.stock_guard import managed, require_legacy

LEASE_SECONDS = 120
logger = logging.getLogger(__name__)
# 合并请求的固定幂等命名空间；同一 shop 合并请求重试得到同一个 itsp 请求号。
MERGE_NAMESPACE = UUID("5d0f1d4e-9b5a-5d3c-8e7a-2c4b6a8d0f21")
FOLLOW_NAMESPACE = UUID("b4e7d2a1-6c3f-5a90-8d1e-7f2a9c4b6d30")


def merge_response(merge: AliasMerge) -> MergeResponse:
    copies = [item for item in merge.copy_manifest if item["action"] == "copy"]
    return MergeResponse(
        id=merge.id,
        source_pn_id=merge.source_pn_id,
        target_pn_id=merge.target_pn_id,
        source_pn=merge.snapshot["source"]["pn"],
        target_pn=merge.snapshot["target"]["pn"],
        status=merge.status,
        copied=sum(item["copied"] for item in copies),
        total=len(copies),
        attempts=merge.attempts,
        error_code=merge.error_code,
        itsp_written=bool(
            ((merge.snapshot or {}).get("itsp_merge") or {}).get("written")
            or ((merge.snapshot or {}).get("itsp_merge") or {}).get("master_merged")
        ),
        created_at=merge.created_at,
        applied_at=merge.applied_at,
    )


def _pn_pair(database: Session, source_id: UUID, target_id: UUID, *, lock: bool) -> tuple[PN, PN]:
    statement = select(PN).where(PN.id.in_([source_id, target_id])).order_by(PN.id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    rows = {pn.id: pn for pn in database.scalars(statement).all()}
    if source_id == target_id:
        raise HTTPException(422, "源 PN 与主 PN 不能相同")
    if len(rows) != 2:
        raise HTTPException(404, "PN 不存在")
    return rows[source_id], rows[target_id]


def _active_work(database: Session, ids) -> bool:
    return any(
        [
            database.scalar(
                select(AgentJob.id)
                .where(AgentJob.pn_id.in_(ids), AgentJob.status.in_(["queued", "running"]))
                .limit(1)
            ),
            database.scalar(
                select(UploadIntent.upload_id)
                .join(Image, Image.id == UploadIntent.image_id)
                .where(Image.pn_id.in_(ids), UploadIntent.status == "prepared")
                .limit(1)
            ),
            database.scalar(
                select(UploadSession.id)
                .where(
                    UploadSession.target_pn_id.in_(ids),
                    UploadSession.consumed_image_id.is_(None),
                    UploadSession.expires_at > now_utc(),
                    # 已移交收件箱的票据由其固定意图检查；归档完成后不再伪忙24h。
                    ~select(ImageInbox.id).where(ImageInbox.upload_id == UploadSession.id).exists(),
                    ~select(ResumableUpload.upload_id)
                    .where(
                        ResumableUpload.upload_id == UploadSession.id,
                        ResumableUpload.status.in_(["cancelled", "expired", "cancelling"]),
                    )
                    .exists(),
                )
                .limit(1)
            ),
            database.scalar(
                select(Image.id).where(Image.pn_id.in_(ids), Image.status == "processing").limit(1)
            ),
            _pending_image_recovery(database, ids),
            _pending_inbox(database, ids),
        ]
    )


def _pending_image_recovery(database: Session, ids) -> bool:
    # 调用方先持 PN 锁；恢复领取也先锁 PN，因此不能在检查后抢到同一 PN。
    # 等待/过期租约仍要保留原图，不能由合并流程判作废弃后删除。
    return (
        database.scalar(
            select(AiImageRecovery.image_id)
            .where(
                AiImageRecovery.pn_id.in_(ids),
                AiImageRecovery.status.in_(["pending", "running", "waiting_cloud"]),
            )
            .limit(1)
        )
        is not None
    )


def _pending_inbox(database: Session, ids) -> bool:
    # 调用方已锁PN；intake/confirm也先持自身对象锁再锁PN后固定目标。
    # 此处只读Inbox，不反向锁，避免与归档的Inbox→PN顺序构成死锁。
    return (
        database.scalar(
            select(ImageInbox.id)
            .where(
                ImageInbox.target_pn_id.in_(ids),
                ImageInbox.status.in_(["receiving", "assigning", "failed"]),
            )
            .limit(1)
        )
        is not None
    )


def _assert_images_settled(database: Session, ids) -> None:
    pending = database.scalar(
        select(Image.id).where(Image.pn_id.in_(ids), Image.status == "processing").limit(1)
    )
    if (
        pending is not None
        or _pending_image_recovery(database, ids)
        or _pending_inbox(database, ids)
    ):
        raise HTTPException(
            409,
            "PN 还有图片处理或恢复未完成，请到商品页查看图片恢复记录，处理完成后再预览合并",
        )


def _snapshot(database: Session, source: PN, target: PN) -> dict:
    sides = {}
    for label, pn in [("source", source), ("target", target)]:
        sides[label] = dict(
            pn_id=str(pn.id),
            pn=pn.pn_display,
            brand=pn.brand,
            summary=pn.summary,
            gallery_revision=pn.gallery_revision,
            updated_at=pn.updated_at.isoformat(),
            skus=[
                dict(
                    id=str(sku.id),
                    grade=sku.grade,
                    qty_on_hand=sku.qty_on_hand,
                    stock_revision=sku.stock_revision,
                    title=sku.title,
                    description=sku.description,
                )
                for sku in database.scalars(
                    select(SKU).where(SKU.pn_id == pn.id).order_by(SKU.grade)
                ).all()
            ],
            images=[
                dict(
                    id=str(image.id),
                    sha256=image.sha256,
                    status=image.status,
                    is_defect=image.is_defect,
                    filename=image.filename,
                    sort_order=image.sort_order,
                    bytes=image.bytes,
                    content_type=image.content_type,
                    oss_key=image.oss_key,
                )
                for image in database.scalars(
                    select(Image)
                    .where(Image.pn_id == pn.id)
                    .order_by(Image.sort_order, Image.created_at, Image.id)
                ).all()
            ],
        )
    return sides


def _token(snapshot: dict) -> str:
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


def itsp_merge_request_id(idempotency_key: UUID) -> UUID:
    """同一 shop 合并请求（客户端幂等键）重试时复用 itsp 的请求号。"""
    return uuid5(MERGE_NAMESPACE, f"merge:{idempotency_key}")


def follow_merge_idempotency_key(source_id: UUID, target_id: UUID) -> UUID:
    return uuid5(FOLLOW_NAMESPACE, f"follow:{source_id}:{target_id}")


def queue_follow_merge(database: Session, *, source_id: UUID, target_id: UUID, actor_id: UUID):
    """itsp 已合并后，用现有 shop 合并服务把 PA 并入 PB；重复调用返回同一任务。"""
    require_legacy(database)
    idempotency_key = follow_merge_idempotency_key(source_id, target_id)
    existing = database.scalar(
        select(AliasMerge).where(AliasMerge.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing
    preview = preview_merge(database, source_id, target_id, actor_id)
    payload = MergeCreate(
        source_pn_id=source_id,
        target_pn_id=target_id,
        version_token=preview.version_token,
        idempotency_key=idempotency_key,
    )
    merge = prepare_merge(database, payload, actor_id, sync_itsp=False)
    # itsp 在进入跟随时已经合并；这类任务同样不能取消，否则会留下
    # “主数据已合并、shop 未合并”的不一致。与人工写穿共用取消守卫。
    meta = dict(merge.snapshot or {})
    itsp_meta = dict(meta.get("itsp_merge") or {})
    # follow 分支只用于取消守卫；publish 不再重复改 link（源 link 已镜像）。
    itsp_meta["case"] = "follow"
    itsp_meta["master_merged"] = True
    meta["itsp_merge"] = itsp_meta
    merge.snapshot = meta
    database.commit()
    return merge


def _actor_username(database: Session, actor_id: UUID) -> str:
    user = database.get(User, actor_id)
    return user.username if user is not None else "system"


def _plan(snapshot: dict) -> list[dict]:
    target_hashes = {item["sha256"]: item for item in snapshot["target"]["images"]}
    result = []
    for image in snapshot["source"]["images"]:
        if image["status"] not in {"gallery", "candidate"}:
            continue
        duplicate = target_hashes.get(image["sha256"])
        action = (
            "copy"
            if duplicate is None
            else "keep_deleted"
            if duplicate["status"] == "deleted"
            else "deduplicate"
        )
        result.append(
            dict(
                source_image_id=image["id"],
                target_image_id=duplicate["id"] if duplicate else None,
                action=action,
                result_status=(
                    "deleted"
                    if action == "keep_deleted"
                    else "gallery"
                    if image["status"] == "gallery"
                    or (duplicate and duplicate["status"] == "gallery")
                    else "candidate"
                ),
                filename=image["filename"],
                is_defect=image["is_defect"] or bool(duplicate and duplicate["is_defect"]),
                source_key=image["oss_key"],
                sha256=image["sha256"],
                content_type=image["content_type"],
                bytes=image["bytes"],
                status=image["status"],
                copied=False,
                source_etag=None,
            )
        )
    return result


def preview_merge(
    database: Session, source_id: UUID, target_id: UUID, actor_id: UUID
) -> MergePreview:
    source, target = _pn_pair(database, source_id, target_id, lock=True)
    for pn in (source, target):
        assert_pn_writable(database, pn)
    _assert_images_settled(database, [source.id, target.id])
    snapshot = _snapshot(database, source, target)
    quantities = defaultdict(int)
    for side in snapshot.values():
        for sku in side["skus"]:
            quantities[sku["grade"]] += sku["qty_on_hand"]
    if max(quantities.values(), default=0) > MAX_QUANTITY:
        raise HTTPException(409, "合并后库存超出数量上限")
    plan = _plan(snapshot)
    public = {
        label: {
            **{k: v for k, v in side.items() if k != "images"},
            "images": [
                {k: item[k] for k in ("id", "filename", "status", "is_defect")}
                for item in side["images"]
            ],
        }
        for label, side in snapshot.items()
    }
    result = MergePreview(
        **public,
        quantities=dict(quantities),
        version_token=_token(snapshot),
        images=[
            {
                k: item[k]
                for k in (
                    "source_image_id",
                    "target_image_id",
                    "action",
                    "result_status",
                    "filename",
                    "is_defect",
                )
            }
            for item in plan
        ],
    )
    return result


def prepare_merge(
    database: Session,
    payload: MergeCreate,
    actor_id: UUID,
    *,
    settings=None,
    actor_user: str | None = None,
    sync_itsp: bool = True,
) -> AliasMerge:
    require_legacy(database)
    key = int.from_bytes(
        hashlib.sha256(f"alias:{payload.idempotency_key}".encode()).digest()[:8], signed=True
    )
    database.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    existing = database.scalar(
        select(AliasMerge).where(AliasMerge.idempotency_key == payload.idempotency_key)
    )
    if existing:
        if (existing.source_pn_id, existing.target_pn_id) != (
            payload.source_pn_id,
            payload.target_pn_id,
        ):
            raise HTTPException(409, "幂等键已用于另一组合并")
        return existing
    source, target = _pn_pair(database, payload.source_pn_id, payload.target_pn_id, lock=True)
    require_legacy(database, (source.id, target.id))
    # 等待 PN 锁期间可能同一请求已完成准备，再查幂等键，避免重试误报预留冲突。
    existing = database.scalar(
        select(AliasMerge).where(AliasMerge.idempotency_key == payload.idempotency_key)
    )
    if existing:
        return existing
    for pn in (source, target):
        assert_pn_writable(database, pn)
    _assert_images_settled(database, [source.id, target.id])
    if _active_work(database, [source.id, target.id]):
        raise HTTPException(409, "PN 还有上传、图片处理、AI 或打包任务，请完成后再合并")
    snapshot = _snapshot(database, source, target)
    if _token(snapshot) != payload.version_token:
        raise HTTPException(409, "PN 已变化，请重新预览合并")
    quantities = defaultdict(int)
    for side in snapshot.values():
        for sku in side["skus"]:
            quantities[sku["grade"]] += sku["qty_on_hand"]
    if max(quantities.values(), default=0) > MAX_QUANTITY:
        raise HTTPException(409, "合并后库存超出数量上限")
    plan = _plan(snapshot)
    for item in plan:
        if item["action"] == "copy":
            extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[
                item["content_type"]
            ]
            item["file_no"] = target.next_image_no
            target.next_image_no += 1
            item["target_filename"] = image_filename(target, item["file_no"], extension)
            item["target_key"] = f"img/{target.id}/{item['target_filename']}"
    if settings is not None and settings.pn_master_write_through:
        source_link = active_link_for_pn(database, source.id, lock=True)
        target_link = active_link_for_pn(database, target.id, lock=True)
        case = (
            "both"
            if source_link is not None and target_link is not None
            else "source_only"
            if source_link is not None
            else "target_only"
            if target_link is not None
            else "none"
        )
        snapshot["itsp_merge"] = {
            "case": case,
            "source_part_id": source_link.part_id if source_link is not None else None,
            "target_part_id": target_link.part_id if target_link is not None else None,
        }
        if sync_itsp and case == "both":
            if not actor_user:
                raise HTTPException(503, "主数据写入未配置操作人")
            try:
                client = build_pn_master_client(settings)
            except PnMasterUnavailable as failure:
                raise HTTPException(503, str(failure) or "主数据写入未配置") from None
            request_id = itsp_merge_request_id(payload.idempotency_key)
            try:
                client.merge_parts(
                    source_part_id=source_link.part_id,
                    target_part_id=target_link.part_id,
                    reason=f"shop 合并 PN 别名（{payload.idempotency_key}）",
                    actor_user=actor_user,
                    request_id=request_id,
                    timeout=120,
                )
            except PnMasterRejected as failure:
                raise HTTPException(
                    409, f"主数据合并被拒绝：{failure}"
                ) from None
            except PnMasterUnavailable as failure:
                raise HTTPException(503, str(failure) or "主数据服务暂不可用") from None
            mirror_link_merged(database, source_link, target_link.part_id)
            snapshot["itsp_merge"]["written"] = True
            database.add(
                AuditLog(
                    actor_id=actor_id,
                    action="pn.itsp_merge",
                    entity="pn",
                    entity_id=source.id,
                    detail={
                        "actor": f"shop:{actor_user}",
                        "source_part_id": source_link.part_id,
                        "target_part_id": target_link.part_id,
                        "request_id": str(request_id),
                    },
                )
            )
    merge = AliasMerge(
        source_pn_id=source.id,
        target_pn_id=target.id,
        idempotency_key=payload.idempotency_key,
        snapshot=snapshot,
        copy_manifest=plan,
        created_by=actor_id,
    )
    database.add(merge)
    database.flush()
    database.add_all(
        [PnMergeReservation(pn_id=pn.id, merge_id=merge.id) for pn in (source, target)]
    )
    prepare_detail = {
        "source_pn_id": str(source.id),
        "target_pn_id": str(target.id),
    }
    if _actor_username(database, actor_id) == SYSTEM_USERNAME:
        prepare_detail["actor"] = SYSTEM_USERNAME
    database.add(
        AuditLog(
            actor_id=actor_id,
            action="alias.prepare",
            entity="pn_merge",
            entity_id=merge.id,
            detail=prepare_detail,
        )
    )
    database.commit()
    return merge


def _locked_merge(database: Session, merge_id: UUID) -> tuple[AliasMerge, PN, PN]:
    merge = database.get(AliasMerge, merge_id)
    if merge is None:
        raise HTTPException(404, "合并任务不存在")
    source, target = _pn_pair(database, merge.source_pn_id, merge.target_pn_id, lock=True)
    database.refresh(merge, with_for_update=True)
    return merge, source, target


def change_merge_state(
    database: Session, merge_id: UUID, actor_id: UUID, *, cancel: bool
) -> AliasMerge:
    if not cancel:
        require_legacy(database)
    merge, _source, _target = _locked_merge(database, merge_id)
    if merge.status == "applied":
        raise HTTPException(409, "合并已完成，不能取消或重复启动")
    if cancel:
        itsp_meta = (merge.snapshot or {}).get("itsp_merge") or {}
        if itsp_meta.get("written") or itsp_meta.get("master_merged"):
            raise HTTPException(
                409,
                {
                    "code": "merge_written_to_master",
                    "message": "主数据已合并，只能重试，不能取消",
                },
            )
        if merge.status != "cancelled":
            merge.status = "cancelled"
            merge.lease_token = None
            merge.locked_until = None
            database.execute(
                delete(PnMergeReservation).where(PnMergeReservation.merge_id == merge.id)
            )
    else:
        if merge.status == "cancelled":
            raise HTTPException(409, "合并已取消，请重新预览")
        if merge.status == "failed":
            merge.status = "queued"
            merge.attempts = 0
            merge.error_code = None
            merge.available_at = now_utc()
    database.add(
        AuditLog(
            actor_id=actor_id,
            action="alias.cancel" if cancel else "alias.retry",
            entity="pn_merge",
            entity_id=merge.id,
            detail={},
        )
    )
    database.commit()
    return merge


def publish_merge(
    database: Session, merge_id: UUID, token: UUID, *, settings=None
) -> bool:
    require_legacy(database)
    merge, source, target = _locked_merge(database, merge_id)
    require_legacy(database, (source.id, target.id))
    if (
        merge.status != "running"
        or merge.lease_token != token
        or not merge.locked_until
        or merge.locked_until <= now_utc()
    ):
        return False
    if any(item["action"] == "copy" and not item["copied"] for item in merge.copy_manifest):
        return False
    reservations = database.scalars(
        select(PnMergeReservation).where(PnMergeReservation.merge_id == merge.id)
    ).all()
    if {row.pn_id for row in reservations} != {source.id, target.id}:
        raise HTTPException(409, "合并预留状态异常")
    if (
        source.merged_into_id
        or target.merged_into_id
        or _active_work(database, [source.id, target.id])
    ):
        raise HTTPException(409, "PN 合并状态已变化")
    current = _snapshot(database, source, target)
    # 预留编号会更新目标updated_at；其他参与发布的数据必须与准备时一致。
    for label in ("source", "target"):
        current[label].pop("updated_at")
        saved = dict(merge.snapshot[label])
        saved.pop("updated_at")
        if current[label] != saved:
            raise HTTPException(409, "PN 合并快照已变化")
    skus = database.scalars(
        select(SKU)
        .where(SKU.pn_id.in_([source.id, target.id]))
        .order_by(SKU.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    by_key = {(sku.pn_id, sku.grade): sku for sku in skus}
    for grade in ("bad", "good"):
        old, new = by_key[source.id, grade], by_key[target.id, grade]
        qty = old.qty_on_hand
        if new.qty_on_hand + qty > MAX_QUANTITY:
            raise HTTPException(409, "合并后库存超出数量上限")
        old.qty_on_hand = 0
        new.qty_on_hand += qty
        old.stock_revision += 1
        new.stock_revision += 1
        for sku, delta in [(old, -qty), (new, qty)]:
            database.add(
                StockTxn(
                    sku_id=sku.id,
                    kind="merge",
                    qty=delta,
                    balance_after=sku.qty_on_hand,
                    reason="人工合并 PN 别名",
                    operator_id=merge.created_by,
                    external_reference=f"alias:{merge.id}:{sku.id}",
                    origin={
                        "merge_id": str(merge.id),
                        "source_pn_id": str(source.id),
                        "target_pn_id": str(target.id),
                    },
                )
            )
        database.execute(update(ImportRow).where(ImportRow.sku_id == old.id).values(sku_id=new.id))
    gallery = gallery_images(database, target)
    for item in merge.copy_manifest:
        image = database.get(Image, UUID(item["source_image_id"]), populate_existing=True)
        if item["action"] != "copy":
            kept = database.get(Image, UUID(item["target_image_id"]))
            if kept.status != "deleted":
                kept.is_defect = item["is_defect"]
                if kept.status == "candidate" and item["result_status"] == "gallery":
                    kept.status = "gallery"
                    gallery.append(kept)
                    if kept.thumbnail_status != "ready":
                        enqueue_thumbnail(database, kept)
            image.status = "deleted"
            image.deleted_at = now_utc()
            continue
        image.pn_id = target.id
        image.file_no = item["file_no"]
        image.filename = item["target_filename"]
        image.oss_key = item["target_key"]
        image.thumb_key = None
        image.thumbnail_status = "pending"
        if image.status == "gallery":
            gallery.append(image)
        job = database.scalar(
            select(AgentJob).where(AgentJob.kind == "thumbnail", AgentJob.image_id == image.id)
        )
        if job is not None:
            job.pn_id = target.id
        enqueue_thumbnail(database, image)
    finish_change(database, source, [])
    finish_change(database, target, gallery)
    source.merged_into_id = target.id
    itsp_meta = (merge.snapshot or {}).get("itsp_merge") or {}
    if settings is not None and settings.pn_master_write_through:
        source_link = active_link_for_pn(database, source.id, lock=True)
        target_link = active_link_for_pn(database, target.id, lock=True)
        actor_user = _actor_username(database, merge.created_by)
        case = itsp_meta.get("case")
        if case == "both" and source_link is not None:
            target_part_id = (
                target_link.part_id if target_link is not None else itsp_meta["target_part_id"]
            )
            mirror_link_merged(database, source_link, target_part_id)
        elif case == "source_only" and source_link is not None and target_link is None:
            bind_link(
                database,
                part_id=source_link.part_id,
                pn=target,
                pn_std=source_link.pn_std,
                version=source_link.upstream_updated_at.isoformat(),
                step="merge",
                actor=actor_user,
                bind_action="pn.itsp_link_bind",
                unbind_action="pn.itsp_link_unbind",
                request_id_value=merge.id,
            )
    # ImportRow 已转向目标 SKU；在现有 PN 锁和同一事务内重建来源与检索投影。
    refresh_catalog(database, target)
    refresh_catalog(database, source)
    merge.status = "applied"
    merge.applied_at = now_utc()
    merge.lease_token = None
    merge.locked_until = None
    merge.error_code = None
    database.execute(delete(PnMergeReservation).where(PnMergeReservation.merge_id == merge.id))
    apply_detail = {
        "source_pn_id": str(source.id),
        "target_pn_id": str(target.id),
        "images": len(merge.copy_manifest),
    }
    if _actor_username(database, merge.created_by) == SYSTEM_USERNAME:
        apply_detail["actor"] = SYSTEM_USERNAME
    database.add(
        AuditLog(
            actor_id=merge.created_by,
            action="alias.apply",
            entity="pn_merge",
            entity_id=merge.id,
            detail=apply_detail,
        )
    )
    database.commit()
    return True


def _register_target_alias(sessions, settings, merge_id: UUID) -> None:
    """只有目标有 link 的合并完成后登记源写法别名；失败只告警，不回滚合并。"""
    with sessions() as database:
        merge = database.get(AliasMerge, merge_id)
        if merge is None or merge.status != "applied":
            return
        meta = (merge.snapshot or {}).get("itsp_merge") or {}
        if meta.get("case") != "target_only" or not meta.get("target_part_id"):
            return
        part_id = int(meta["target_part_id"])
        pn_raw = (merge.snapshot or {}).get("source", {}).get("pn") or ""
        actor_user = _actor_username(database, merge.created_by)
    if not pn_raw:
        return
    try:
        client = build_pn_master_client(settings)
        try:
            detail = client.get_part(part_id, actor_user=actor_user)
        except (PnMasterRejected, PnMasterUnavailable):
            detail = None
        outcome = ensure_alias(
            client,
            part_id,
            pn_raw,
            actor_user=actor_user,
            request_id=uuid5(FOLLOW_NAMESPACE, f"merge-alias:{merge_id}"),
            detail=detail,
        )
    except PnMasterUnavailable as failure:
        logger.warning("PN 合并后别名登记失败 part=%s 原因=%s", part_id, failure)
        return
    except PnMasterRejected as failure:
        outcome = "conflict"
        logger.warning("PN 合并后别名登记被拒绝 part=%s code=%s", part_id, failure.code)
    if outcome == "conflict":
        logger.warning("PN 合并后别名已属于其他 part：%s -> %s", pn_raw, part_id)


def process_one_merge(
    sessions, storage: Storage, cloud: CloudImages, *, settings=None
) -> bool:
    with sessions.begin() as database:
        if managed(database):
            # 保留待处理任务及预留。接管后不能继续复制图片或发布旧数量账。
            return False
        now = now_utc()
        merge = database.scalar(
            select(AliasMerge)
            .where(
                or_(
                    and_(AliasMerge.status == "queued", AliasMerge.available_at <= now),
                    and_(AliasMerge.status == "running", AliasMerge.locked_until <= now),
                )
            )
            .order_by(AliasMerge.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if merge is None:
            return False
        if merge.status == "running":
            merge.attempts += 1
            if merge.attempts >= 3:
                merge.status = "failed"
                merge.error_code = "lease_expired"
                merge.lease_token = None
                merge.locked_until = None
                return True
        merge.status = "running"
        merge.lease_token = uuid4()
        merge.locked_until = now + timedelta(seconds=LEASE_SECONDS)
        merge_id, token = merge.id, merge.lease_token
        item = next(
            (
                dict(row)
                for row in merge.copy_manifest
                if row["action"] == "copy" and not row["copied"]
            ),
            None,
        )
    try:
        if item is not None:
            if item["source_etag"] is None:
                head = storage.head(item["source_key"])
                if (
                    head.size_bytes != item["bytes"]
                    or head.content_type != item["content_type"]
                    or head.sha256 != item["sha256"]
                ):
                    raise ValueError("源图片元数据变化")
                item["source_etag"] = head.etag
                with sessions.begin() as database:
                    merge = database.scalar(
                        select(AliasMerge).where(AliasMerge.id == merge_id).with_for_update()
                    )
                    if merge.status != "running" or merge.lease_token != token:
                        return True
                    merge.copy_manifest = [
                        item if row["source_image_id"] == item["source_image_id"] else row
                        for row in merge.copy_manifest
                    ]
            cloud.copy(
                item["source_key"],
                item["target_key"],
                item["source_etag"],
                sha256=item["sha256"],
                content_type=item["content_type"],
                expected_bytes=item["bytes"],
            )
            with sessions.begin() as database:
                merge = database.scalar(
                    select(AliasMerge).where(AliasMerge.id == merge_id).with_for_update()
                )
                if (
                    merge.status != "running"
                    or merge.lease_token != token
                    or merge.locked_until <= now_utc()
                ):
                    return True
                item["copied"] = True
                merge.copy_manifest = [
                    item if row["source_image_id"] == item["source_image_id"] else row
                    for row in merge.copy_manifest
                ]
                merge.attempts = 0
                if any(
                    row["action"] == "copy" and not row["copied"] for row in merge.copy_manifest
                ):
                    merge.status = "queued"
                    merge.lease_token = None
                    merge.locked_until = None
                    return True
        applied = False
        with sessions() as database:
            applied = publish_merge(database, merge_id, token, settings=settings)
        if applied and settings is not None and settings.pn_master_write_through:
            _register_target_alias(sessions, settings, merge_id)
    except CloudPaused:
        with sessions.begin() as database:
            merge = database.scalar(
                select(AliasMerge).where(AliasMerge.id == merge_id).with_for_update()
            )
            if merge.status == "running" and merge.lease_token == token:
                merge.status = "queued"
                merge.error_code = "cloud_paused"
                merge.available_at = now_utc()
                merge.lease_token = None
                merge.locked_until = None
    except Exception:
        # 保留清单/预留让人工重试或取消；不泄露 URL、凭据和上游正文。
        with sessions.begin() as database:
            merge = database.scalar(
                select(AliasMerge).where(AliasMerge.id == merge_id).with_for_update()
            )
            if merge.status == "running" and merge.lease_token == token:
                merge.attempts += 1
                merge.status = "failed" if merge.attempts >= 3 else "queued"
                merge.error_code = "cloud_copy_or_publish_failed"
                merge.available_at = now_utc() + timedelta(seconds=5 * merge.attempts)
                merge.lease_token = None
                merge.locked_until = None
    return True
