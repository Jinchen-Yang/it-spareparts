"""图库顺序、版本与序列化；调用修改方法前必须持有 PN 行锁。"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.image_schemas import ImageResponse
from app.models import PN, AuditLog, Image, now_utc
from app.services.alias_guard import assert_pn_writable
from app.services.storage import Storage


def get_storage(request: Request) -> Storage:
    return request.app.state.storage


StorageDep = Annotated[Storage, Depends(get_storage)]


def serialize_image(image: Image, storage: Storage) -> ImageResponse:
    return ImageResponse(
        file_no=image.file_no,
        filename=image.filename,
        id=image.id,
        pn_id=image.pn_id,
        url=storage.signed_get(image.oss_key),
        thumb_url=(
            storage.signed_get(image.thumb_key)
            if image.thumb_key and image.thumbnail_status == "ready"
            else None
        ),
        width=image.width,
        height=image.height,
        bytes=image.bytes,
        content_type=image.content_type,
        source=image.source,
        status=image.status,
        sort_order=image.sort_order,
        is_defect=image.is_defect,
        has_foreign_watermark=image.has_foreign_watermark,
        thumbnail_status=image.thumbnail_status,
        created_at=image.created_at,
    )


def lock_pn(database: Session, pn_id) -> PN:
    pn = database.scalar(
        select(PN).where(PN.id == pn_id).with_for_update().execution_options(populate_existing=True)
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    assert_pn_writable(database, pn)
    return pn


def check_revision(pn: PN, expected: int) -> None:
    if pn.gallery_revision != expected:
        raise HTTPException(
            409, "图库已被其他人修改，请刷新后重试", headers={"ETag": f'"{pn.gallery_revision}"'}
        )


def gallery_images(database: Session, pn: PN) -> list[Image]:
    return list(
        database.scalars(
            select(Image)
            .where(Image.pn_id == pn.id, Image.status == "gallery")
            .order_by(Image.sort_order, Image.created_at, Image.id)
        )
    )


def finish_change(database: Session, pn: PN, images: list[Image]) -> None:
    for position, image in enumerate(images):
        image.sort_order = position
    pn.has_image = bool(images)
    pn.gallery_revision += 1
    pn.updated_at = now_utc()


def audit(database: Session, actor_id, image: Image, action: str, detail: dict) -> None:
    database.add(
        AuditLog(
            actor_id=actor_id, action=action, entity="image", entity_id=image.id, detail=detail
        )
    )
