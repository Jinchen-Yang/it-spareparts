"""NocoDB 原生界面的同源访问门禁，不向代理返回会话或数据库凭据。"""

from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app.auth import AdminDep, SessionDep
from app.models import Image
from app.services.gallery import StorageDep

router = APIRouter(prefix="/nocodb", tags=["原生协作表"])


def _current_native_user(header: str, cookie: str) -> str | None:
    # 只转发本次原生登录态。不得将主站或商城的登录凭据传给第三方。
    if header and cookie and header != cookie:
        return None
    headers = {"xc-auth": header} if header else {"Cookie": f"nc_token={cookie}"}
    try:
        with httpx.Client(trust_env=False, timeout=3.0, follow_redirects=False) as client:
            reply = client.get("http://shop-collab:8081/api/v1/auth/user/me", headers=headers)
        if reply.status_code != 200:
            return None
        person = reply.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(person, dict) or any(
        person.get(key) for key in ("blocked", "deleted_at", "is_deleted")
    ):
        return None
    return person.get("id")


@router.get("/access", status_code=204)
def access(auth: AdminDep, request: Request):
    settings = request.app.state.settings
    if settings.unified_mode and request.headers.get("x-native-check") == "1":
        header = request.headers.get("x-native-auth", "")
        cookie = request.headers.get("x-native-cookie", "")
        if header or cookie:
            expected = settings.native_user_for(auth.user.id)
            if not expected or _current_native_user(header, cookie) != expected:
                raise HTTPException(403, "请核对协作表登录人员及账号绑定")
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
