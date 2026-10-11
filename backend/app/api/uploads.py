"""浏览器只获得临时对象的直传凭证，最终图库 key 仅由服务端写入。"""

from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter

from app.auth import AuthDep, SessionDep
from app.image_schemas import UploadSignInput, UploadSignResponse
from app.models import UploadSession, now_utc
from app.services.gallery import StorageDep

router = APIRouter(prefix="/uploads", tags=["图片上传"])


@router.post("/sign", response_model=UploadSignResponse)
def sign_upload(payload: UploadSignInput, database: SessionDep, auth: AuthDep, storage: StorageDep):
    upload_id = uuid4()
    key = f"uploads/{auth.user.id}/{upload_id}"
    expires_at = now_utc() + timedelta(minutes=10)
    form = storage.sign_upload(key, payload.bytes, payload.content_type, expires_at)
    ticket = UploadSession(
        id=upload_id,
        user_id=auth.user.id,
        staging_key=key,
        filename=payload.filename,
        bytes=payload.bytes,
        content_type=payload.content_type,
        expires_at=expires_at,
    )
    database.add(ticket)
    database.commit()
    return UploadSignResponse(
        upload_id=upload_id,
        method=form.method,
        url=form.url,
        fields=form.fields,
        headers=form.headers,
        expires_at=form.expires_at,
    )
