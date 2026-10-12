"""两阶段 PN 合并：固定快照、云内复制、最后原子发布图库和数量账。"""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from uuid import UUID, uuid4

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
    now_utc,
)
from app.services.alias_guard import assert_pn_writable
from app.services.catalog import refresh_catalog
from app.services.cloud_images import CloudImages
from app.services.cloud_service import CloudPaused
from app.services.gallery import finish_change, gallery_images
from app.services.image_names import image_filename
from app.services.queue import enqueue_thumbnail
from app.services.storage import Storage

LEASE_SECONDS = 120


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


def prepare_merge(database: Session, payload: MergeCreate, actor_id: UUID) -> AliasMerge:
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
    database.add(
        AuditLog(
            actor_id=actor_id,
            action="alias.prepare",
            entity="pn_merge",
            entity_id=merge.id,
            detail={"source_pn_id": str(source.id), "target_pn_id": str(target.id)},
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
    merge, _source, _target = _locked_merge(database, merge_id)
    if merge.status == "applied":
        raise HTTPException(409, "合并已完成，不能取消或重复启动")
    if cancel:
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


def publish_merge(database: Session, merge_id: UUID, token: UUID) -> bool:
    merge, source, target = _locked_merge(database, merge_id)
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
    # ImportRow 已转向目标 SKU；在现有 PN 锁和同一事务内重建来源与检索投影。
    refresh_catalog(database, target)
    refresh_catalog(database, source)
    merge.status = "applied"
    merge.applied_at = now_utc()
    merge.lease_token = None
    merge.locked_until = None
    merge.error_code = None
    database.execute(delete(PnMergeReservation).where(PnMergeReservation.merge_id == merge.id))
    database.add(
        AuditLog(
            actor_id=merge.created_by,
            action="alias.apply",
            entity="pn_merge",
            entity_id=merge.id,
            detail={
                "source_pn_id": str(source.id),
                "target_pn_id": str(target.id),
                "images": len(merge.copy_manifest),
            },
        )
    )
    database.commit()
    return True


def process_one_merge(sessions, storage: Storage, cloud: CloudImages) -> bool:
    with sessions.begin() as database:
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
        with sessions() as database:
            publish_merge(database, merge_id, token)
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
