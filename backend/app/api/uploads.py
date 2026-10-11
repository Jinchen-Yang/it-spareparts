"""浏览器只获得临时对象的直传凭证，最终图库 key 仅由服务端写入。"""

from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.auth import AuthDep, SessionDep
from app.image_schemas import (
    FilenameMatch,
    MatchedPn,
    UploadMatchInput,
    UploadMatchResponse,
    UploadSignInput,
    UploadSignResponse,
)
from app.models import PN, UploadSession, now_utc
from app.services.gallery import StorageDep
from app.services.pn import pn_from_filename

router = APIRouter(prefix="/uploads", tags=["图片上传"])


@router.post("/match", response_model=UploadMatchResponse)
def match_filenames(payload: UploadMatchInput, database: SessionDep, auth: AuthDep):
    parsed = [(filename, *pn_from_filename(filename)) for filename in payload.filenames]
    # 仅查询卡片所需列，不触发图库、SKU 或存储访问；空标识和超长归一值不可能命中。
    normalized = {pn_norm for _, _, pn_norm in parsed if 0 < len(pn_norm) <= 256}
    matches = {}
    if normalized:
        rows = database.execute(
            select(PN.id, PN.pn_display, PN.pn_norm, PN.brand, PN.category_major).where(
                PN.pn_norm.in_(normalized)
            )
        ).mappings()
        matches = {row["pn_norm"]: MatchedPn.model_validate(dict(row)) for row in rows}
    return UploadMatchResponse(
        items=[
            FilenameMatch(
                filename=filename,
                raw_pn=raw_pn,
                pn_norm=pn_norm,
                pn=matches.get(pn_norm),
            )
            for filename, raw_pn, pn_norm in parsed
        ]
    )


@router.post("/sign", response_model=UploadSignResponse)
def sign_upload(payload: UploadSignInput, database: SessionDep, auth: AuthDep, storage: StorageDep):
    if payload.pn_id is not None and database.get(PN, payload.pn_id) is None:
        raise HTTPException(404, "PN 不存在")
    upload_id = uuid4()
    key = f"uploads/{auth.user.id}/{upload_id}"
    expires_at = now_utc() + timedelta(minutes=10)
    form = storage.sign_upload(key, payload.bytes, payload.content_type, expires_at)
    ticket = UploadSession(
        target_pn_id=payload.pn_id,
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
