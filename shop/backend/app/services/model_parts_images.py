"""按 itsp 稳定身份读取商城 PN 主图，缩略图与原图共用同一张图库记录。"""

from io import BytesIO
from time import monotonic
from typing import Annotated

from PIL import Image as PillowImage
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PN, CatalogPartLink, Image
from app.services.model_parts import DTO, PartId
from app.services.product_views import main_image_id_statement
from app.services.storage import Storage, StorageError

MAX_IMAGE_BATCH = 100


class ImageQuery(DTO):
    partIds: Annotated[list[PartId], Field(max_length=MAX_IMAGE_BATCH)]


class PartImage(DTO):
    partId: PartId
    thumbnailUrl: str | None
    imageUrl: str | None


class ImageReply(DTO):
    items: list[PartImage]


def read_model_part_image_keys(
    database: Session, ids: list[str]
) -> dict[str, tuple[str, str | None]]:
    """只返回有效映射和可展示主图。未生成的缩略图不能用于列表或导出。"""
    if not ids:
        return {}
    statement = (
        select(CatalogPartLink.part_id, Image.oss_key, Image.thumb_key, Image.thumbnail_status)
        .select_from(CatalogPartLink)
        .join(PN, CatalogPartLink.pn_id == PN.id)
        .join(Image, Image.id == main_image_id_statement())
        .where(
            CatalogPartLink.source_namespace == "itsp",
            CatalogPartLink.status == "active",
            CatalogPartLink.part_id.in_({int(part_id) for part_id in ids}),
            PN.catalog_active.is_(True),
            PN.merged_into_id.is_(None),
        )
    )
    return {
        str(part_id): (key, thumb if state == "ready" else None)
        for part_id, key, thumb, state in database.execute(statement)
    }


def read_model_part_images(database: Session, ids: list[str], storage: Storage) -> ImageReply:
    signed = {
        part_id: (storage.signed_get(key), storage.signed_get(thumb) if thumb else None)
        for part_id, (key, thumb) in read_model_part_image_keys(database, ids).items()
    }
    items = []
    for part_id in ids:
        image, thumb = signed.get(part_id, (None, None))
        items.append(PartImage(partId=part_id, imageUrl=image, thumbnailUrl=thumb))
    return ImageReply(items=items)


def read_model_part_thumbnails(
    database: Session, ids: list[str], storage: Storage
) -> dict[str, bytes]:
    """只取已发布主图的缩略对象。导出线程会结束只读事务再等待存储。"""
    keys = read_model_part_image_keys(database, ids)
    database.close()
    deadline = monotonic() + 30
    output = {}

    def check_deadline():
        if monotonic() >= deadline:
            raise TimeoutError

    for pid, (_, thumb) in keys.items():
        if monotonic() >= deadline:
            break
        if not thumb:
            continue
        try:
            raw = storage.read_limited(thumb, 512 * 1024, check=check_deadline)
            with PillowImage.open(BytesIO(raw)) as image:
                if image.format not in {"JPEG", "WEBP", "PNG"} or max(image.size) > 2048:
                    continue
                image.thumbnail((128, 96))
                buffer = BytesIO()
                image.convert("RGB").save(buffer, "JPEG", quality=82)
                output[pid] = buffer.getvalue()
        except (
            StorageError,
            OSError,
            ValueError,
            TimeoutError,
            PillowImage.DecompressionBombError,
        ):
            continue
    return output
