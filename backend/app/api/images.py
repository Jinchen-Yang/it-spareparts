"""图片登记与图库修改；PN 行锁和版本共同保护排序及主图选择。"""

import logging
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Response
from sqlalchemy import select

from app.auth import AuthDep, SessionDep
from app.image_schemas import (
    MAX_GALLERY_REVISION,
    MAX_UPLOAD_BYTES,
    ImageMutationResponse,
    ImageRegistrationResponse,
    ImageUpdate,
    RegisterImageInput,
)
from app.models import PN, Image, UploadSession, now_utc
from app.services.gallery import (
    StorageDep,
    audit,
    check_revision,
    finish_change,
    gallery_images,
    lock_pn,
    serialize_image,
)
from app.services.image_processing import ImageValidationError, inspect_image
from app.services.queue import enqueue_thumbnail
from app.services.storage import ObjectNotFound, StorageError

router = APIRouter(prefix="/images", tags=["图库"])
logger = logging.getLogger(__name__)


def _owned_ticket(database, upload_id: UUID, actor_id: UUID, *, lock: bool = False):
    statement = select(UploadSession).where(UploadSession.id == upload_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    ticket = database.scalar(statement)
    if ticket is None:
        raise HTTPException(404, "上传凭证不存在")
    if ticket.user_id != actor_id:
        raise HTTPException(403, "不能使用其他账号的上传凭证")
    return ticket


def _consumed_upload(ticket, payload, response, database, storage):
    """持票据锁后重查消费结果；旧请求不能恢复后来删除的图片。"""
    if not ticket.consumed_image_id:
        return None
    image = database.get(Image, ticket.consumed_image_id)
    if image is None or image.pn_id != payload.pn_id:
        raise HTTPException(409, "上传已登记到其他商品，请重新选择文件上传")
    pn = lock_pn(database, image.pn_id)
    database.refresh(image)
    if image.status == "deleted":
        raise HTTPException(409, "图片已删除，请重新选择文件上传")
    database.commit()
    response.status_code = 200
    response.headers["ETag"] = f'"{pn.gallery_revision}"'
    return ImageRegistrationResponse(
        image=serialize_image(image, storage),
        duplicate=True,
        restored=False,
        gallery_revision=pn.gallery_revision,
    )


@router.post("", response_model=ImageRegistrationResponse, status_code=201)
def register_image(
    payload: RegisterImageInput,
    response: Response,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    actor_id = auth.user.id
    ticket = _owned_ticket(database, payload.upload_id, actor_id)
    if ticket.consumed_image_id:
        ticket = _owned_ticket(database, payload.upload_id, actor_id, lock=True)
        existing = _consumed_upload(ticket, payload, response, database, storage)
        if existing is not None:
            return existing
        raise HTTPException(409, "上传凭证状态已变化，请重试")
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择文件上传")
    if database.scalar(select(PN.id).where(PN.id == payload.pn_id)) is None:
        raise HTTPException(404, "PN 不存在")
    staging_key, expected_bytes, content_type = (
        ticket.staging_key,
        ticket.bytes,
        ticket.content_type,
    )
    # 远程存储与解码期间既不持行锁，也不占用数据库连接池。
    database.commit()
    try:
        data = storage.read_limited(staging_key, MAX_UPLOAD_BYTES)
    except ObjectNotFound:
        # 并发重试可能已登记并清理临时对象；不能误报“尚未上传”。
        ticket = _owned_ticket(database, payload.upload_id, actor_id, lock=True)
        existing = _consumed_upload(ticket, payload, response, database, storage)
        if existing is not None:
            return existing
        if ticket.expires_at <= now_utc():
            raise HTTPException(410, "上传凭证已过期，请重新选择文件上传") from None
        raise HTTPException(409, "图片尚未上传，请先完成文件上传") from None
    if len(data) != expected_bytes:
        raise HTTPException(422, "图片实际大小与申请上传时不一致")
    try:
        info = inspect_image(data, content_type)
    except ImageValidationError as error:
        raise HTTPException(422, str(error)) from None
    key = f"img/{payload.pn_id}/{info.sha256}.{info.extension}"
    storage.put_if_absent(key, data, info.content_type)
    # 存储完成后才进入短事务，重新确认票据、目标 PN 和图片的当前状态。
    ticket = _owned_ticket(database, payload.upload_id, actor_id, lock=True)
    existing = _consumed_upload(ticket, payload, response, database, storage)
    if existing is not None:
        return existing
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择文件上传")
    pn = lock_pn(database, payload.pn_id)
    image = database.scalar(select(Image).where(Image.pn_id == pn.id, Image.sha256 == info.sha256))
    duplicate = image is not None and image.status != "deleted"
    restored = image is not None and image.status == "deleted"
    gallery = gallery_images(database, pn)
    if image is None:
        image = Image(
            pn_id=pn.id,
            oss_key=key,
            sha256=info.sha256,
            width=info.width,
            height=info.height,
            bytes=info.bytes,
            content_type=info.content_type,
            source=payload.source,
            is_defect=payload.is_defect,
            uploaded_by=auth.user.id,
            sort_order=len(gallery),
        )
        database.add(image)
        database.flush()
        gallery.append(image)
        enqueue_thumbnail(database, image)
        finish_change(database, pn, gallery)
        audit(
            database,
            auth.user.id,
            image,
            "image_create",
            {"source": image.source, "is_defect": image.is_defect},
        )
    elif restored:
        # 恢复保留原始来源和瑕疵标记，避免重传相同文件悄悄改变分类。
        image.status = "gallery"
        image.deleted_at = None
        gallery.append(image)
        if image.thumbnail_status != "ready":
            enqueue_thumbnail(database, image)
        finish_change(database, pn, gallery)
        audit(database, auth.user.id, image, "image_restore", {})
    ticket.consumed_image_id = image.id
    ticket.consumed_at = now_utc()
    database.commit()
    try:
        storage.delete_staging(ticket.staging_key)
    except StorageError:
        logger.warning("临时上传对象清理失败，将由存储生命周期清理")
    response.status_code = 200 if duplicate or restored else 201
    response.headers["ETag"] = f'"{pn.gallery_revision}"'
    return ImageRegistrationResponse(
        image=serialize_image(image, storage),
        duplicate=duplicate,
        restored=restored,
        gallery_revision=pn.gallery_revision,
    )


def locked_image(database, image_id: UUID):
    image = database.get(Image, image_id)
    if image is None:
        raise HTTPException(404, "图片不存在")
    pn = lock_pn(database, image.pn_id)
    database.refresh(image)
    if image.status == "deleted":
        raise HTTPException(404, "图片已删除")
    return pn, image


@router.patch("/{image_id}", response_model=ImageMutationResponse)
def update_image(
    image_id: UUID,
    payload: ImageUpdate,
    response: Response,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    pn, image = locked_image(database, image_id)
    check_revision(pn, payload.expected_revision)
    before = (image.status, image.sort_order, image.is_defect)
    gallery = gallery_images(database, pn)
    if payload.status == "gallery" and image.status == "candidate":
        image.status = "gallery"
        image.sort_order = len(gallery)
        gallery.append(image)
    if payload.is_defect is not None:
        image.is_defect = payload.is_defect
    if payload.sort_order is not None:
        if image.status != "gallery":
            raise HTTPException(422, "候选图须先移入图库才能排序")
        if payload.sort_order >= len(gallery):
            raise HTTPException(422, "排序位置超出图库范围")
        gallery.remove(image)
        gallery.insert(payload.sort_order, image)
        image.sort_order = payload.sort_order
    if before != (image.status, image.sort_order, image.is_defect):
        finish_change(database, pn, gallery)
        audit(database, auth.user.id, image, "image_update", payload.model_dump(exclude_unset=True))
    database.commit()
    response.headers["ETag"] = f'"{pn.gallery_revision}"'
    return ImageMutationResponse(
        image=serialize_image(image, storage), gallery_revision=pn.gallery_revision
    )


@router.delete("/{image_id}", status_code=204)
def delete_image(
    image_id: UUID,
    response: Response,
    database: SessionDep,
    auth: AuthDep,
    if_match: Annotated[str | None, Header()] = None,
):
    if if_match is None:
        raise HTTPException(428, "删除图片需要提供图库版本 If-Match")
    if not re.fullmatch(r'"(0|[1-9][0-9]{0,9})"', if_match):
        raise HTTPException(422, "If-Match 必须为带双引号的图库版本号")
    revision = int(if_match[1:-1])
    if revision > MAX_GALLERY_REVISION:
        raise HTTPException(422, "图库版本号超出范围")
    pn, image = locked_image(database, image_id)
    check_revision(pn, revision)
    gallery = [item for item in gallery_images(database, pn) if item.id != image.id]
    image.status = "deleted"
    image.deleted_at = now_utc()
    finish_change(database, pn, gallery)
    audit(database, auth.user.id, image, "image_delete", {})
    database.commit()
    response.headers["ETag"] = f'"{pn.gallery_revision}"'
