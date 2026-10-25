"""浏览器只获得临时对象的直传凭证，最终图库 key 仅由服务端写入。"""

from uuid import UUID

from fastapi import APIRouter, Response
from sqlalchemy import select

from app.auth import AuthDep, SessionDep
from app.image_schemas import (
    FilenameMatch,
    MatchedPn,
    ResumableUploadInput,
    ResumableUploadResponse,
    UploadMatchInput,
    UploadMatchResponse,
    UploadPartSignResponse,
    UploadSignInput,
    UploadSignResponse,
)
from app.models import PN
from app.services import resumable
from app.services.alias_guard import resolve_pn
from app.services.gallery import StorageDep
from app.services.pn import pn_from_filename
from app.services.upload_sign import sign_upload as create_signed_upload

router = APIRouter(prefix="/uploads", tags=["图片上传"])


@router.post("/resumable", response_model=ResumableUploadResponse)
def initialize_resumable(
    payload: ResumableUploadInput, database: SessionDep, auth: AuthDep, storage: StorageDep
):
    return resumable.initialize(database, auth.user.id, payload, storage)


@router.get("/{upload_id}/resumable", response_model=ResumableUploadResponse)
def resumable_status(upload_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    return resumable.status(database, upload_id, auth.user.id, storage)


@router.post("/{upload_id}/parts/{number}/sign", response_model=UploadPartSignResponse)
def sign_resumable_part(
    upload_id: UUID, number: int, database: SessionDep, auth: AuthDep, storage: StorageDep
):
    return resumable.sign_part(database, upload_id, auth.user.id, number, storage)


@router.post("/{upload_id}/complete", response_model=ResumableUploadResponse)
def complete_resumable(upload_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    return resumable.complete(database, upload_id, auth.user.id, storage)


@router.delete("/{upload_id}/resumable", status_code=204)
def cancel_resumable(upload_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    resumable.cancel(database, upload_id, auth.user.id, storage)
    return Response(status_code=204)


@router.post("/match", response_model=UploadMatchResponse)
def match_filenames(payload: UploadMatchInput, database: SessionDep, auth: AuthDep):
    parsed = [(filename, *pn_from_filename(filename)) for filename in payload.filenames]
    # 仅查询卡片所需列，不触发图库、SKU 或存储访问；空标识和超长归一值不可能命中。
    normalized = {pn_norm for _, _, pn_norm in parsed if 0 < len(pn_norm) <= 256}
    matches = {}
    if normalized:
        rows = database.scalars(select(PN).where(PN.pn_norm.in_(normalized))).all()
        for original in rows:
            resolved = resolve_pn(database, original.id) if original.merged_into_id else original
            matches[original.pn_norm] = MatchedPn(
                id=resolved.id,
                pn_norm=resolved.pn_norm,
                pn_display=resolved.pn_display,
                brand=resolved.brand,
                category_major=resolved.category_major,
            )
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
    result = create_signed_upload(database, auth.user.id, payload, storage)
    database.commit()
    return result
