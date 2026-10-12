"""NocoDB 原生界面的同源访问门禁，不向代理返回会话或数据库凭据。"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import RedirectResponse

from app.auth import AdminDep, SessionDep
from app.models import Image
from app.services.gallery import StorageDep

router = APIRouter(prefix="/nocodb", tags=["原生协作表"])


@router.get("/access", status_code=204)
def access(auth: AdminDep):
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/images/{image_id}")
def native_image(image_id: UUID, database: SessionDep, auth: AdminDep, storage: StorageDep):
    image = database.get(Image, image_id)
    if image is None or image.status != "gallery" or image.deleted_at is not None:
        raise HTTPException(404, "图库图片不存在或已移除")
    key = (
        image.thumb_key if image.thumb_key and image.thumbnail_status == "ready" else image.oss_key
    )
    return RedirectResponse(
        storage.signed_get(key),
        status_code=302,
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
    )
