"""OSS 分片会话：数据库只保存身份和进度，所有远程操作在短事务外。"""

import hashlib
import re
from dataclasses import asdict
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.image_schemas import ResumableUploadResponse
from app.inbox_models import ImageInbox
from app.models import ResumableUpload, UploadIntent, UploadSession, now_utc
from app.services.alias_guard import lock_writable_pns
from app.services.inbox_guard import ticket_inbox
from app.services.registration import owned_ticket
from app.services.storage import ObjectNotFound, StorageError

PART_SIZE = 1024 * 1024
LEASE_SECONDS = 120


def _load(database, identifier, actor, *, lock=False):
    ticket = owned_ticket(database, identifier, actor, lock=lock)
    query = select(ResumableUpload).where(ResumableUpload.upload_id == identifier)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    upload = database.scalar(query)
    if upload is None:
        raise HTTPException(404, "分片上传会话不存在")
    return ticket, upload


def _expired(ticket):
    return ticket.expires_at <= now_utc() and ticket.consumed_image_id is None


def _response(ticket, upload, database):
    status = upload.status
    # 已受理收件箱绑定 completed 票据；即便接收响应丢失且24h过期，
    # 客户端仍能恢复原upload_id并幂等查询收件箱，而不能重新上传分片。
    accepted = upload.status == "completed" and ticket_inbox(database, ticket.id) is not None
    if _expired(ticket) and not accepted:
        status = "expired"
    elif status == "initializing":
        raise HTTPException(409, "上传会话正在初始化，请稍后重试")
    elif status == "cancelling":
        status = "cancelled"
    return ResumableUploadResponse(
        upload_id=ticket.id,
        status=status,
        part_size=upload.part_size,
        parts=upload.parts,
        expires_at=ticket.expires_at,
        bytes=ticket.bytes,
        filename=ticket.filename,
        content_type=ticket.content_type,
        pn_id=ticket.target_pn_id,
    )


def _lease(upload):
    if upload.lease_until and upload.lease_until > now_utc():
        raise HTTPException(409, "上传会话正在处理，请稍后查询状态重试")
    token = uuid4()
    upload.operation_token = token
    upload.lease_until = now_utc() + timedelta(seconds=LEASE_SECONDS)
    return token


def _release(database, identifier, actor, token, *, status=None, parts=None):
    ticket, upload = _load(database, identifier, actor, lock=True)
    if upload.operation_token == token:
        upload.operation_token = None
        upload.lease_until = None
        if status is not None:
            upload.status = status
        if parts is not None:
            upload.parts = [asdict(part) for part in parts]
    database.commit()
    return ticket, upload


def _fingerprint(ticket):
    return hashlib.sha256(f"multipart:{ticket.id}".encode()).hexdigest()


def _late_initialization_cleanup(upload):
    # 被取消后，迟到的初始化仍可能在 OSS 创建新 uploadId（包括响应丢失）。
    # 使旧清理操作失去提交权，避免其随后重新写入 cleaned_at 掩盖新的残留。
    upload.cleaned_at = None
    if upload.status in {"cancelled", "cancelling", "expired", "completed"}:
        if upload.status == "cancelled":
            upload.status = "cancelling"
        upload.operation_token = None
        upload.lease_until = None


def initialize(database, actor, payload, storage):
    upload = database.scalar(
        select(ResumableUpload).where(
            ResumableUpload.user_id == actor,
            ResumableUpload.client_request_id == payload.client_request_id,
        )
    )
    if upload is None:
        if payload.pn_id is not None:
            lock_writable_pns(database, [payload.pn_id])
        identifier = uuid4()
        ticket = UploadSession(
            id=identifier,
            user_id=actor,
            target_pn_id=payload.pn_id,
            staging_key=f"uploads/{actor}/{identifier}",
            filename=payload.filename,
            bytes=payload.bytes,
            content_type=payload.content_type,
            expires_at=now_utc() + timedelta(hours=24),
        )
        database.add(ticket)
        database.flush()
        database.add(
            ResumableUpload(
                upload_id=identifier, user_id=actor, client_request_id=payload.client_request_id
            )
        )
        try:
            database.commit()
        except IntegrityError:
            database.rollback()
            upload = database.scalar(
                select(ResumableUpload).where(
                    ResumableUpload.user_id == actor,
                    ResumableUpload.client_request_id == payload.client_request_id,
                )
            )
            if upload is None:
                raise
            identifier = upload.upload_id
    else:
        identifier = upload.upload_id
    ticket, upload = _load(database, identifier, actor, lock=True)
    if (ticket.filename, ticket.bytes, ticket.content_type, ticket.target_pn_id) != (
        payload.filename,
        payload.bytes,
        payload.content_type,
        payload.pn_id,
    ):
        raise HTTPException(409, "同一上传请求编号不能用于不同文件或商品")
    if upload.status != "initializing" or _expired(ticket):
        database.commit()
        return status(database, identifier, actor, storage)
    token = _lease(upload)
    key, content_type, fingerprint = ticket.staging_key, ticket.content_type, _fingerprint(ticket)
    database.commit()
    try:
        remote_id = storage.start_multipart(key, content_type, fingerprint)
    except StorageError:
        ticket, upload = _load(database, identifier, actor, lock=True)
        if upload.operation_token != token:
            _late_initialization_cleanup(upload)
        else:
            upload.operation_token = upload.lease_until = None
        database.commit()
        raise
    ticket, upload = _load(database, identifier, actor, lock=True)
    if upload.operation_token != token:
        _late_initialization_cleanup(upload)
        database.commit()
        raise HTTPException(409, "上传会话状态已变化，请重新查询")
    upload.storage_upload_id = remote_id
    upload.status = "uploading"
    upload.operation_token = upload.lease_until = None
    database.commit()
    return _response(ticket, upload, database)


def _validate_parts(ticket, upload, parts, *, complete=False):
    count = (ticket.bytes + upload.part_size - 1) // upload.part_size
    numbers = [part.part_number for part in parts]
    if len(numbers) != len(set(numbers)) or len(numbers) > count:
        raise HTTPException(422, "OSS 分片数量与申请文件不一致")
    for part in parts:
        expected = min(upload.part_size, ticket.bytes - (part.part_number - 1) * upload.part_size)
        if (
            not 1 <= part.part_number <= count
            or part.size_bytes != expected
            or not re.fullmatch(r"[0-9a-fA-F]{32}", part.etag)
        ):
            raise HTTPException(422, "OSS 分片序号、大小或 ETag 无效，请重新上传该分片")
    if complete and set(numbers) != set(range(1, count + 1)):
        raise HTTPException(409, "文件尚有未上传的分片，请继续上传")
    return sorted(parts, key=lambda part: part.part_number)


def status(database, identifier, actor, storage):
    ticket, upload = _load(database, identifier, actor)
    key, remote_id, initial_status = ticket.staging_key, upload.storage_upload_id, upload.status
    database.commit()
    if _expired(ticket) or initial_status in {
        "completed",
        "cancelled",
        "cancelling",
        "expired",
        "initializing",
    }:
        return _response(ticket, upload, database)
    if initial_status == "completing":
        if not upload.lease_until or upload.lease_until <= now_utc():
            return complete(database, identifier, actor, storage)
        return _response(ticket, upload, database)
    try:
        parts = _validate_parts(ticket, upload, storage.list_parts(key, remote_id))
    except ObjectNotFound:
        # 与另一个完成请求交错时，OSS 已删除 uploadId，但会话可能已经完成。
        database.expire_all()
        ticket, upload = _load(database, identifier, actor)
        database.commit()
        if upload.status != initial_status:
            return status(database, identifier, actor, storage)
        raise
    ticket, upload = _load(database, identifier, actor, lock=True)
    if upload.status == "uploading":
        upload.parts = [asdict(part) for part in parts]
    database.commit()
    return _response(ticket, upload, database)


def sign_part(database, identifier, actor, number, storage):
    ticket, upload = _load(database, identifier, actor, lock=True)
    if _expired(ticket):
        raise HTTPException(410, "分片上传会话已过期，请重新选择文件")
    if upload.status != "uploading":
        raise HTTPException(409, "当前上传状态不能上传新分片")
    if ticket.target_pn_id is not None:
        lock_writable_pns(database, [ticket.target_pn_id])
    count = (ticket.bytes + upload.part_size - 1) // upload.part_size
    if not 1 <= number <= count:
        raise HTTPException(422, "分片序号超出文件范围")
    size = min(upload.part_size, ticket.bytes - (number - 1) * upload.part_size)
    expires = min(ticket.expires_at, now_utc() + timedelta(minutes=10))
    key, remote_id = ticket.staging_key, upload.storage_upload_id
    database.commit()
    return storage.sign_part(key, remote_id, number, size, expires)


def _completed_object(storage, ticket):
    try:
        info = storage.head(ticket.staging_key)
    except ObjectNotFound:
        return False
    if (
        info.size_bytes != ticket.bytes
        or info.content_type != ticket.content_type
        or info.request_fingerprint != _fingerprint(ticket)
    ):
        raise HTTPException(422, "合并对象与上传会话的大小、类型或身份不一致")
    return True


def complete(database, identifier, actor, storage):
    ticket, upload = _load(database, identifier, actor, lock=True)
    if upload.status == "completed" and ticket_inbox(database, identifier) is not None:
        database.commit()
        return _response(ticket, upload, database)
    if _expired(ticket):
        raise HTTPException(410, "分片上传会话已过期，请重新选择文件")
    if upload.status == "completed":
        database.commit()
        return _response(ticket, upload, database)
    if upload.status not in {"uploading", "completing"}:
        raise HTTPException(409, "当前会话不能完成上传")
    token = _lease(upload)
    upload.status = "completing"
    key, remote_id = ticket.staging_key, upload.storage_upload_id
    database.commit()
    parts = None
    try:
        if not _completed_object(storage, ticket):
            parts = _validate_parts(
                ticket, upload, storage.list_parts(key, remote_id), complete=True
            )
            # 先记录本次经过核对的列表，OSS 仍按每片 ETag 原子验证，拒绝被并发覆盖的片。
            current_ticket, current = _load(database, identifier, actor, lock=True)
            if current.operation_token != token:
                raise HTTPException(409, "上传会话状态已变化")
            current.parts = [asdict(part) for part in parts]
            database.commit()
            try:
                storage.complete_multipart(key, remote_id, parts)
            except StorageError:
                # 完成请求响应丢失时，HEAD 指纹和字节数确认真实结果，不重新传文件。
                if not _completed_object(storage, ticket):
                    raise
            if not _completed_object(storage, ticket):
                raise HTTPException(409, "合并结果尚未可见，请稍后查询状态")
    except HTTPException:
        _release(database, identifier, actor, token, status="uploading")
        raise
    except StorageError:
        _release(database, identifier, actor, token)
        raise
    ticket, upload = _release(database, identifier, actor, token, status="completed", parts=parts)
    return _response(ticket, upload, database)


def assert_ready(database, ticket):
    upload = database.get(ResumableUpload, ticket.id, populate_existing=True)
    if upload is not None and upload.status != "completed":
        raise HTTPException(409, "请先完成分片上传再登记图片")


def cancel(database, identifier, actor, storage, *, expired=False):
    ticket, upload = _load(database, identifier, actor, lock=True)
    inbox_item = ticket_inbox(database, identifier)
    if inbox_item is not None and (not expired or inbox_item.received_at is None):
        raise HTTPException(409, "照片已进入收件箱，未收妥源文件不能取消或清理")
    consumed_cleanup = expired and (ticket.consumed_image_id is not None or inbox_item is not None)
    if not consumed_cleanup and (
        ticket.consumed_image_id is not None or database.get(UploadIntent, identifier) is not None
    ):
        raise HTTPException(409, "图片已经进入登记流程，不能取消上传")
    if upload.cleaned_at is not None:
        database.commit()
        return
    token = _lease(upload)
    upload.status = "completed" if consumed_cleanup else "expired" if expired else "cancelling"
    key, remote_id = ticket.staging_key, upload.storage_upload_id
    database.commit()
    try:
        storage.abort_multipart(key, remote_id)
        storage.delete_staging(key)
    except StorageError:
        # 后台继续重试清理；不允许失败后再次签名或登记。
        raise
    ticket, upload = _load(database, identifier, actor, lock=True)
    if upload.operation_token == token:
        upload.status = "completed" if consumed_cleanup else "expired" if expired else "cancelled"
        upload.cleaned_at = now_utc()
        upload.operation_token = upload.lease_until = None
    database.commit()


def cleanup_one(sessions, storage):
    with sessions() as database:
        row = database.execute(
            select(ResumableUpload.upload_id, ResumableUpload.user_id)
            .join(UploadSession, UploadSession.id == ResumableUpload.upload_id)
            .where(
                ResumableUpload.cleaned_at.is_(None),
                ~select(ImageInbox.id)
                .where(
                    ImageInbox.upload_id == UploadSession.id,
                    ImageInbox.received_at.is_(None),
                )
                .exists(),
                or_(
                    UploadSession.consumed_image_id.is_not(None),
                    ~select(UploadIntent.upload_id)
                    .where(UploadIntent.upload_id == UploadSession.id)
                    .exists(),
                ),
                or_(
                    UploadSession.expires_at <= now_utc(),
                    ResumableUpload.status.in_(["cancelling", "expired"]),
                ),
                or_(
                    ResumableUpload.lease_until.is_(None), ResumableUpload.lease_until <= now_utc()
                ),
            )
            .order_by(UploadSession.expires_at)
            .limit(1)
        ).first()
        if row is None:
            return False
        database.commit()
        try:
            cancel(database, row.upload_id, row.user_id, storage, expired=True)
        except (StorageError, HTTPException):
            database.rollback()
        return True
