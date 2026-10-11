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
from app.models import Image, UploadSession, now_utc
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


@router.post("", response_model=ImageRegistrationResponse, status_code=201)
def register_image(
    payload: RegisterImageInput,
    response: Response,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    ticket = database.scalar(
        select(UploadSession).where(UploadSession.id == payload.upload_id).with_for_update()
    )
    if ticket is None:
        raise HTTPException(404, "上传凭证不存在")
    if ticket.user_id != auth.user.id:
        raise HTTPException(403, "不能使用其他账号的上传凭证")
    if ticket.consumed_image_id:
        image = database.get(Image, ticket.consumed_image_id)
        if image is None or image.pn_id != payload.pn_id or image.status == "deleted":
            raise HTTPException(409, "上传已登记或图片已删除，请重新选择文件上传")
        pn = lock_pn(database, image.pn_id)
        database.refresh(image)
        if image.status == "deleted":
            raise HTTPException(409, "图片已删除，请重新选择文件上传")
        response.status_code = 200
        return ImageRegistrationResponse(
            image=serialize_image(image, storage),
            duplicate=True,
            restored=False,
            gallery_revision=pn.gallery_revision,
        )
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择文件上传")
    try:
        data = storage.read_limited(ticket.staging_key, MAX_UPLOAD_BYTES)
    except ObjectNotFound:
        raise HTTPException(409, "图片尚未上传，请先完成文件上传") from None
    if len(data) != ticket.bytes:
        raise HTTPException(422, "图片实际大小与申请上传时不一致")
    try:
        info = inspect_image(data, ticket.content_type)
    except ImageValidationError as error:
        raise HTTPException(422, str(error)) from None
    pn = lock_pn(database, payload.pn_id)
    image = database.scalar(select(Image).where(Image.pn_id == pn.id, Image.sha256 == info.sha256))
    duplicate = image is not None and image.status != "deleted"
    restored = image is not None and image.status == "deleted"
    gallery = gallery_images(database, pn)
    if image is None:
        key = f"img/{pn.id}/{info.sha256}.{info.extension}"
        storage.put_if_absent(key, data, info.content_type)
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
