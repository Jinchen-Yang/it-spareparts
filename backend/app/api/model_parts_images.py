"""供有备件查看权限的员工批量读取商城图库主图。"""

from fastapi import APIRouter, HTTPException, Response

from app.api.model_parts import Reader
from app.api.part_gallery import GalleryClient
from app.services.model_parts_images import (
    ImageQuery,
    ImageReply,
    fetch_model_part_images,
)
from app.services.shop_gallery_client import ShopGalleryUnavailable

router = APIRouter(prefix="/model-parts", tags=["model-parts"])


@router.post("/images")
def pool_images(
    body: ImageQuery, reader: Reader, client: GalleryClient, response: Response
) -> ImageReply:
    actor = reader.get("sub")
    if not actor:
        raise HTTPException(401, "缺少登录身份")
    response.headers["Cache-Control"] = "no-store"
    try:
        return fetch_model_part_images(client, body.partIds, actor)
    except ShopGalleryUnavailable:
        raise HTTPException(
            503, "备件图库暂不可用", headers={"Cache-Control": "no-store"}
        ) from None
