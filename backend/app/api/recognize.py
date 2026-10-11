"""授权云端处理本人贴码图，把短时图片 URL 交给模型；不消费票据或自动建档。"""

import math
from dataclasses import dataclass
from threading import BoundedSemaphore
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import AuthDep, SessionDep
from app.image_schemas import MatchedPn
from app.models import PN, UploadSession, now_utc
from app.recognize_schemas import RecognizedCandidate, RecognizeInput, RecognizeResponse
from app.services.alias_guard import resolve_pn
from app.services.cloud_images import CloudImages, get_cloud_images
from app.services.gallery import StorageDep
from app.services.image_processing import ImageValidationError
from app.services.pn import normalize_pn
from app.services.storage import ObjectNotFound, Storage
from app.services.vision import (
    VisionAdapter,
    VisionBusy,
    VisionCandidate,
    VisionInvalidResponse,
    VisionResult,
)

router = APIRouter(prefix="/recognize", tags=["拍照识别"])
# 限制云端校验、副本生成和模型调用整个流程，避免无界提交远程处理。
RECOGNITION_SLOTS = BoundedSemaphore(2)


def get_vision(request: Request) -> VisionAdapter:
    return request.app.state.vision


VisionDep = Annotated[VisionAdapter, Depends(get_vision)]


@dataclass(frozen=True)
class TicketSnapshot:
    staging_key: str
    bytes: int
    content_type: str


def _ticket_snapshot(database: Session, upload_id: UUID, actor_id: UUID) -> TicketSnapshot:
    # 只读标量，不复用 ORM 旧快照；模型调用结束后再次检查票据当前状态。
    ticket = database.execute(
        select(
            UploadSession.user_id,
            UploadSession.staging_key,
            UploadSession.bytes,
            UploadSession.content_type,
            UploadSession.expires_at,
            UploadSession.consumed_image_id,
        ).where(UploadSession.id == upload_id)
    ).one_or_none()
    if ticket is None:
        raise HTTPException(404, "上传凭证不存在")
    if ticket.user_id != actor_id:
        raise HTTPException(403, "不能使用其他账号的上传凭证")
    if ticket.consumed_image_id is not None:
        raise HTTPException(409, "图片已登记，请重新选择贴码照")
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新上传贴码照")
    snapshot = TicketSnapshot(ticket.staging_key, ticket.bytes, ticket.content_type)
    database.commit()
    return snapshot


def _recognition_url(cloud: CloudImages, storage: Storage, ticket: TicketSnapshot) -> str:
    try:
        info = cloud.inspect(ticket.staging_key, ticket.content_type)
        if info.bytes != ticket.bytes:
            raise HTTPException(422, "图片实际大小与申请上传时不一致")
        remote = cloud.recognition(ticket.staging_key, ticket.content_type)
    except ImageValidationError as error:
        raise HTTPException(422, str(error)) from None
    return storage.signed_get(remote.key, expires_in=120)


def _normalized_candidates(result: VisionResult) -> list[RecognizedCandidate]:
    # 适配器先校验模型 JSON；业务层仍校验归一后的长度，防止 Unicode 大写扩展越界。
    if not isinstance(result, VisionResult) or not isinstance(result.candidates, list):
        raise VisionInvalidResponse()
    if len(result.candidates) > 10:
        raise VisionInvalidResponse()
    unique: dict[str, RecognizedCandidate] = {}
    for candidate in result.candidates:
        if not isinstance(candidate, VisionCandidate) or not isinstance(candidate.pn, str):
            raise VisionInvalidResponse()
        raw_pn = candidate.pn.strip()
        confidence = candidate.confidence
        if (
            not 0 < len(raw_pn) <= 256
            or type(confidence) not in (int, float)
            or not 0 <= confidence <= 1
            or not math.isfinite(confidence)
            or "\x00" in raw_pn
        ):
            raise VisionInvalidResponse()
        try:
            raw_pn.encode("utf-8")
        except UnicodeEncodeError:
            raise VisionInvalidResponse() from None
        pn_norm = normalize_pn(raw_pn)
        if not 0 < len(pn_norm) <= 256:
            raise VisionInvalidResponse()
        previous = unique.get(pn_norm)
        if previous is None or confidence > previous.confidence:
            unique[pn_norm] = RecognizedCandidate(
                raw_pn=raw_pn, pn_norm=pn_norm, confidence=confidence
            )
    return list(unique.values())


def _match_candidates(
    database: Session, upload_id: UUID, actor_id: UUID, candidates: list[RecognizedCandidate]
) -> RecognizeResponse:
    _ticket_snapshot(database, upload_id, actor_id)
    if candidates:
        rows = database.scalars(
            select(PN).where(PN.pn_norm.in_([candidate.pn_norm for candidate in candidates]))
        ).all()
        existing = {}
        for original in rows:
            pn = resolve_pn(database, original.id) if original.merged_into_id else original
            existing[original.pn_norm] = MatchedPn(
                id=pn.id,
                pn_display=pn.pn_display,
                pn_norm=pn.pn_norm,
                brand=pn.brand,
                category_major=pn.category_major,
            )
        for candidate in candidates:
            candidate.pn = existing.get(candidate.pn_norm)
    # Python 稳定排序保留同置信度候选原有顺序；已有 PN 始终排在新 PN 之前。
    candidates.sort(key=lambda candidate: (candidate.pn is None, -candidate.confidence))
    unique = []
    seen = set()
    for candidate in candidates:
        key = ("known", candidate.pn.id) if candidate.pn else ("new", candidate.pn_norm)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    database.commit()
    return RecognizeResponse(candidates=unique)


@router.post("", response_model=RecognizeResponse)
async def recognize(
    payload: RecognizeInput,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    vision: VisionDep,
    cloud: Annotated[CloudImages, Depends(get_cloud_images)],
):
    if not RECOGNITION_SLOTS.acquire(blocking=False):
        raise VisionBusy()
    try:
        actor_id = auth.user.id
        ticket = await run_in_threadpool(_ticket_snapshot, database, payload.upload_id, actor_id)
        try:
            image_url = await run_in_threadpool(_recognition_url, cloud, storage, ticket)
        except ObjectNotFound:
            # 登记可能已清理临时图：重查可区分已消费、过期和尚未完成上传。
            await run_in_threadpool(_ticket_snapshot, database, payload.upload_id, actor_id)
            raise HTTPException(409, "图片尚未上传，请先完成文件上传") from None
        # 从云端校验到等待模型期间不持有数据库事务、行锁或连接池连接。
        try:
            result = await vision.recognize_pn(image_url, "image/jpeg")
        except ImageValidationError as error:
            raise HTTPException(422, str(error)) from None
        candidates = _normalized_candidates(result)
        return await run_in_threadpool(
            _match_candidates, database, payload.upload_id, actor_id, candidates
        )
    finally:
        RECOGNITION_SLOTS.release()
