"""浏览器直传凭证的共用创建逻辑；是否提交由调用方决定。"""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.image_schemas import UploadSignInput, UploadSignResponse
from app.models import UploadSession, now_utc
from app.services.alias_guard import lock_writable_pns
from app.services.storage import Storage


def sign_upload(
    database: Session, actor_id: UUID, payload: UploadSignInput, storage: Storage
) -> UploadSignResponse:
    # 目标 PN 由调用方先校验；这里仍复用写出屏障，避免签名后被合并或暂停。
    if payload.pn_id is not None:
        lock_writable_pns(database, [payload.pn_id])
    upload_id = uuid4()
    key = f"uploads/{actor_id}/{upload_id}"
    expires_at = now_utc() + timedelta(minutes=10)
    form = storage.sign_upload(key, payload.bytes, payload.content_type, expires_at)
    database.add(
        UploadSession(
            target_pn_id=payload.pn_id,
            id=upload_id,
            user_id=actor_id,
            staging_key=key,
            filename=payload.filename,
            bytes=payload.bytes,
            content_type=payload.content_type,
            expires_at=expires_at,
        )
    )
    return UploadSignResponse(
        upload_id=upload_id,
        method=form.method,
        url=form.url,
        fields=form.fields,
        headers=form.headers,
        expires_at=form.expires_at,
    )
