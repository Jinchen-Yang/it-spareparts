"""整机池的图库读取独立于目录及库存；不持数据库事务等待商城。"""

from base64 import b64decode
from io import BytesIO
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit

from PIL import Image as PillowImage
from pydantic import AfterValidator, Field, ValidationError

from app.schemas.model_parts import Id, Payload
from app.services.shop_gallery_client import ShopGalleryClient, ShopGalleryUnavailable


def _image_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("https", "http")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("图库地址无效")
    return value


ImageUrl = Annotated[
    str, Field(strict=True, max_length=8192), AfterValidator(_image_url)
]


class ImageQuery(Payload):
    partIds: list[Id] = Field(max_length=100)


class PartImage(Payload):
    partId: Id
    thumbnailUrl: ImageUrl | None
    imageUrl: ImageUrl | None


class ImageReply(Payload):
    items: list[PartImage] = Field(max_length=100)


def fetch_model_part_images(
    client: ShopGalleryClient, ids: list[str], actor: str
) -> ImageReply:
    if not ids:
        return ImageReply(items=[])
    reply = client.request(
        "GET",
        "/api/integrations/gallery/model-parts/images",
        actor_user=actor,
        params={"partIds": ",".join(ids)},
    )
    if reply.status_code != 200:
        raise ShopGalleryUnavailable("图库批量查询未成功")
    try:
        images = ImageReply.model_validate(reply.body)
    except ValidationError:
        raise ShopGalleryUnavailable("图库响应无效") from None
    if [item.partId for item in images.items] != ids:
        raise ShopGalleryUnavailable("图库响应中的备件身份不匹配")
    return images


def fetch_model_part_thumbnails(
    client: ShopGalleryClient, ids: list[str], actor: str
) -> dict[str, bytes]:
    """只向配置好的商城服务获取图片；下载 ID 与目录快照一致。"""
    result = {}
    deadline = monotonic() + 60
    for start in range(0, len(ids), 25):
        if monotonic() >= deadline:
            break
        batch = ids[start : start + 25]
        try:
            response = client.request(
                "GET",
                "/api/integrations/gallery/model-parts/thumbnails",
                actor_user=actor,
                params={"partIds": ",".join(batch)},
            )
        except ShopGalleryUnavailable:
            break
        if response.status_code != 200 or not isinstance(response.body, dict):
            break
        rows = response.body.get("items")
        if (
            not isinstance(rows, list)
            or len(rows) != len(batch)
            or any(
                not isinstance(row, dict) or row.get("partId") != pid
                for pid, row in zip(batch, rows, strict=True)
            )
        ):
            break
        for pid, row in zip(batch, rows, strict=True):
            encoded = row.get("jpeg")
            if not isinstance(encoded, str) or len(encoded) > 65536:
                continue
            try:
                data = b64decode(encoded, validate=True)
                with PillowImage.open(BytesIO(data)) as image:
                    if image.format != "JPEG" or image.width > 128 or image.height > 96:
                        continue
                    image.load()
                result[pid] = data
            except (ValueError, OSError, PillowImage.DecompressionBombError):
                continue
    return result
