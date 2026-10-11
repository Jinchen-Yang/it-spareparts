"""图片登记与图库修改；PN 行锁和版本共同保护排序及主图选择。"""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response

from app.auth import AuthDep, SessionDep
from app.image_schemas import (
    MAX_GALLERY_REVISION,
    ImageMutationResponse,
    ImageRegistrationResponse,
    ImageUpdate,
    RegisterImageInput,
)
from app.models import Image, now_utc
from app.services.cloud_images import CloudImages, get_cloud_images
from app.services.gallery import (
    StorageDep,
    audit,
    check_revision,
    finish_change,
    gallery_images,
    lock_pn,
    serialize_image,
)
from app.services.registration import owned_ticket, prepare_intent, publish_intent

router = APIRouter(prefix="/images", tags=["图库"])


@router.post("", response_model=ImageRegistrationResponse, status_code=201)
def register_image(
    payload: RegisterImageInput,
    response: Response,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    cloud: Annotated[CloudImages, Depends(get_cloud_images)],
):
    actor_id = auth.user.id
    prepare_intent(database, actor_id, payload, cloud)
    ticket = owned_ticket(database, payload.upload_id, actor_id)
    if ticket.target_pn_id is not None and ticket.target_pn_id != payload.pn_id:
        raise HTTPException(409, "上传已登记到其他商品，请重新选择文件上传")
    if ticket.consumed_image_id is not None:
        image = database.get(Image, ticket.consumed_image_id)
        if image is None or image.pn_id != payload.pn_id:
            raise HTTPException(409, "上传已登记到其他商品，请重新选择文件上传")
        pn = lock_pn(database, image.pn_id)
        database.refresh(image)
        if image.status == "deleted":
            raise HTTPException(409, "图片已删除，请重新选择文件上传")
        database.commit()
        duplicate, restored = True, False
    else:
        database.commit()
        image, pn, duplicate, restored = publish_intent(database, ticket.id, cloud, storage)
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
    if image.status in {"deleted", "processing"}:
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
