"""只编排云端操作；先落库意图，复制成功后发布，崩溃后沿原编号恢复。"""

import logging
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.image_schemas import RegisterImageInput
from app.models import PN, Image, UploadIntent, UploadSession, now_utc
from app.services.alias_guard import assert_pn_writable
from app.services.cloud_images import CloudImages
from app.services.cloud_service import CloudPaused
from app.services.gallery import audit, finish_change, gallery_images, lock_pn
from app.services.image_names import image_filename
from app.services.image_processing import ImageValidationError
from app.services.inbox_guard import assert_not_inbox
from app.services.queue import enqueue_thumbnail
from app.services.storage import ObjectNotFound, Storage, StorageError

logger = logging.getLogger(__name__)
# 外部集成没有 shop 用户时显式传 None；未传仍沿用上传票据所有者。
_UNSET = object()


def owned_ticket(database: Session, upload_id: UUID, actor_id: UUID, *, lock=False):
    statement = select(UploadSession).where(UploadSession.id == upload_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    ticket = database.scalar(statement)
    if ticket is None:
        raise HTTPException(404, "上传凭证不存在")
    if ticket.user_id != actor_id:
        raise HTTPException(403, "不能使用其他账号的上传凭证")
    return ticket


def _bound_pn(ticket: UploadSession, pn_id: UUID):
    if ticket.target_pn_id is not None and ticket.target_pn_id != pn_id:
        raise HTTPException(409, "上传凭证已绑定其他 PN，请重新上传")


def reserve_remote_image(
    database: Session,
    pn: PN,
    info,
    *,
    actor_id: UUID | None,
    source: str,
    original_filename: str = "",
    source_url: str | None = None,
    is_defect: bool = False,
    uploaded_by: UUID | None | object = _UNSET,
) -> tuple[Image, bool]:
    """调用方先锁 PN；只预留编号，不提交或发起网络操作。"""
    assert_pn_writable(database, pn)
    image = database.scalar(select(Image).where(Image.pn_id == pn.id, Image.sha256 == info.sha256))
    if image is not None:
        return image, False
    file_no = pn.next_image_no
    pn.next_image_no += 1
    filename = image_filename(pn, file_no, info.extension)
    image = Image(
        pn_id=pn.id,
        file_no=file_no,
        filename=filename,
        original_filename=original_filename,
        oss_key=f"img/{pn.id}/{filename}",
        sha256=info.sha256,
        width=info.width,
        height=info.height,
        bytes=info.bytes,
        content_type=info.content_type,
        source=source,
        source_url=source_url,
        is_defect=is_defect,
        uploaded_by=actor_id if uploaded_by is _UNSET else uploaded_by,
        status="processing",
        sort_order=0,
    )
    database.add(image)
    database.flush()
    return image, True


def publish_remote_image(
    database: Session,
    pn: PN,
    image: Image,
    *,
    actor_id: UUID | None,
    status: str = "gallery",
    allow_restore: bool = True,
    promote_candidate: bool = False,
    audit_detail: dict | None = None,
) -> tuple[bool, bool]:
    """云复制成功后在 PN 锁内发布；AI 可禁止恢复人工删除的图片。"""
    assert_pn_writable(database, pn)
    if status not in {"gallery", "candidate"}:
        raise ValueError("发布图片只能进入图库或候选区")
    duplicate = image.status in {"gallery", "candidate"}
    promoted = promote_candidate and status == "gallery" and image.status == "candidate"
    if promoted and actor_id is None:
        raise ValueError("候选图提升需要明确的人工确认")
    restored = image.status == "deleted"
    if (duplicate and not promoted) or (restored and not allow_restore):
        return True, False
    gallery = gallery_images(database, pn)
    image.status = status
    image.deleted_at = None
    if status == "gallery":
        gallery.append(image)
    if image.thumbnail_status != "ready":
        enqueue_thumbnail(database, image)
    finish_change(database, pn, gallery)
    audit(
        database,
        actor_id,
        image,
        "image_promote" if promoted else "image_restore" if restored else "image_create",
        {
            "source": image.source,
            "is_defect": image.is_defect,
            "filename": image.filename,
            "original_filename": image.original_filename,
            "bytes": image.bytes,
            **(audit_detail or {}),
        },
    )
    return duplicate, restored


def prepare_intent(
    database: Session,
    actor_id: UUID,
    payload: RegisterImageInput,
    cloud: CloudImages,
    *,
    uploaded_by: UUID | None | object = _UNSET,
):
    from app.services.resumable import assert_ready

    ticket = owned_ticket(database, payload.upload_id, actor_id)
    assert_not_inbox(database, ticket.id)
    _bound_pn(ticket, payload.pn_id)
    assert_ready(database, ticket)
    if ticket.consumed_image_id is not None or database.get(UploadIntent, ticket.id) is not None:
        database.commit()
        return
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择文件上传")
    if database.get(PN, payload.pn_id) is None:
        raise HTTPException(404, "PN 不存在")
    staging_key, content_type, expected_bytes = (
        ticket.staging_key,
        ticket.content_type,
        ticket.bytes,
    )
    database.commit()
    try:
        info = cloud.inspect(staging_key, content_type)
    except ObjectNotFound:
        ticket = owned_ticket(database, payload.upload_id, actor_id, lock=True)
        if (
            ticket.consumed_image_id is not None
            or database.get(UploadIntent, ticket.id) is not None
        ):
            database.commit()
            return
        if ticket.expires_at <= now_utc():
            raise HTTPException(410, "上传凭证已过期，请重新选择文件上传") from None
        raise HTTPException(409, "图片尚未上传，请先完成文件上传") from None
    except ImageValidationError as error:
        raise HTTPException(422, str(error)) from None
    if info.bytes != expected_bytes:
        raise HTTPException(422, "图片实际大小与申请上传时不一致")
    ticket = owned_ticket(database, payload.upload_id, actor_id, lock=True)
    assert_not_inbox(database, ticket.id)
    _bound_pn(ticket, payload.pn_id)
    assert_ready(database, ticket)
    if ticket.consumed_image_id is not None or database.get(UploadIntent, ticket.id) is not None:
        database.commit()
        return
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择文件上传")
    pn = lock_pn(database, payload.pn_id)
    image, _ = reserve_remote_image(
        database,
        pn,
        info,
        actor_id=actor_id,
        source=payload.source,
        original_filename=ticket.filename,
        is_defect=payload.is_defect,
        uploaded_by=uploaded_by,
    )
    ticket.target_pn_id = pn.id
    database.add(UploadIntent(upload_id=ticket.id, image_id=image.id, source_etag=info.source_etag))
    # 远程操作前持久化源快照、目标和编号。无远程调用持有数据库事务。
    database.commit()


def publish_intent(
    database: Session,
    upload_id: UUID,
    cloud: CloudImages,
    storage: Storage,
    *,
    actor_id: UUID | None | object = _UNSET,
    audit_detail: dict | None = None,
    before_commit=None,
):
    """调用方已经鉴权或来自内部恢复队列；返回 image、PN、重复和恢复标记。"""
    ticket = database.get(UploadSession, upload_id)
    intent = database.get(UploadIntent, upload_id)
    if ticket is None or intent is None:
        raise HTTPException(409, "上传登记状态已变化，请重试")
    image = database.get(Image, intent.image_id)
    source_key, target_key, etag = ticket.staging_key, image.oss_key, intent.source_etag
    sha256, content_type, expected_bytes = image.sha256, image.content_type, image.bytes
    needs_copy = image.status == "processing"
    database.commit()
    if needs_copy:
        cloud.copy(
            source_key,
            target_key,
            etag,
            sha256=sha256,
            content_type=content_type,
            expected_bytes=expected_bytes,
        )
    ticket = database.scalar(
        select(UploadSession)
        .where(UploadSession.id == upload_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    intent = database.get(UploadIntent, upload_id, populate_existing=True)
    image = database.get(Image, intent.image_id, populate_existing=True)
    pn = lock_pn(database, image.pn_id)
    database.refresh(image)
    if ticket.consumed_image_id is not None:
        if image.status == "deleted":
            raise HTTPException(409, "图片已删除，请重新选择文件上传")
        if before_commit is not None:
            before_commit(database, image, pn, True, False)
        database.commit()
        return image, pn, True, False
    duplicate, restored = publish_remote_image(
        database,
        pn,
        image,
        actor_id=ticket.user_id if actor_id is _UNSET else actor_id,
        audit_detail={
            "upload_id": str(ticket.id),
            "original_filename": ticket.filename,
            **(audit_detail or {}),
        },
    )
    ticket.consumed_image_id = image.id
    ticket.consumed_at = now_utc()
    intent.status = "done"
    intent.completed_at = now_utc()
    intent.error = None
    if before_commit is not None:
        before_commit(database, image, pn, duplicate, restored)
    database.commit()
    try:
        storage.delete_staging(source_key)
    except StorageError:
        logger.warning("临时上传对象清理失败，将由存储生命周期清理")
    return image, pn, duplicate, restored


def recover_one(sessions, cloud: CloudImages, storage: Storage) -> bool:
    """失败意图最多自动重试三次；员工主动重试仍可继续，编号不会重分配。"""
    with sessions.begin() as database:
        intent = database.scalar(
            select(UploadIntent)
            .where(
                UploadIntent.status == "prepared",
                UploadIntent.attempts < 3,
                UploadIntent.available_at <= now_utc(),
            )
            .order_by(UploadIntent.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if intent is None:
            return False
        upload_id = intent.upload_id
        intent.attempts += 1
        claimed_attempt = intent.attempts
        # 同步调用最多 90 秒，过期后可重新领取；重复云操作本身必须幂等。
        intent.available_at = now_utc() + timedelta(seconds=120)
        claimed_until = intent.available_at
    try:
        with sessions() as database:
            publish_intent(database, upload_id, cloud, storage)
    except CloudPaused as error:
        with sessions.begin() as database:
            intent = database.scalar(
                select(UploadIntent).where(UploadIntent.upload_id == upload_id).with_for_update()
            )
            if (
                intent is not None
                and intent.status == "prepared"
                and intent.attempts == claimed_attempt
                and intent.available_at == claimed_until
            ):
                intent.attempts = max(0, intent.attempts - 1)
                intent.available_at = now_utc()
                intent.error = str(error)
    except Exception as error:
        with sessions.begin() as database:
            intent = database.get(UploadIntent, upload_id)
            if intent is not None and intent.status != "done":
                intent.error = f"云端图片登记暂未完成（{type(error).__name__}），可重新登记"
    return True
