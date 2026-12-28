"""授权云端处理本人贴码图，把短时图片 URL 交给模型；不消费票据或自动建档。"""

import logging
import math
from dataclasses import dataclass
from threading import BoundedSemaphore
from time import perf_counter
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import AuthDep, SessionDep
from app.models import UploadSession, now_utc
from app.recognize_schemas import RecognizedCandidate, RecognizeInput, RecognizeResponse
from app.services.cloud_images import CloudImages, get_cloud_images
from app.services.gallery import StorageDep
from app.services.image_processing import ImageValidationError
from app.services.pn import normalize_pn
from app.services.recognition_categories import recognition_category_options
from app.services.recognition_matches import match_recognized_candidates
from app.services.storage import ObjectNotFound, Storage
from app.services.vision import (
    VisionAdapter,
    VisionBusy,
    VisionCandidate,
    VisionInvalidResponse,
    VisionResult,
)

router = APIRouter(prefix="/recognize", tags=["拍照识别"])
logger = logging.getLogger(__name__)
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
    from app.services.inbox_guard import assert_not_inbox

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
    assert_not_inbox(database, upload_id)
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


def _normalized_categories(result: VisionResult) -> tuple[str | None, float | None]:
    # 模型未给品类、给了 unknown 或置信度非法时按无品类处理，不影响候选。
    category = result.item_category
    confidence = result.category_confidence
    if category is not None:
        if not isinstance(category, str) or not 0 < len(category) <= 64:
            return None, None
        category = category.strip()
    if confidence is not None and (
        type(confidence) not in (int, float)
        or not 0 <= confidence <= 1
        or not math.isfinite(confidence)
    ):
        return None, None
    if category in (None, "", "unknown"):
        return None, confidence
    return category, confidence


def _category_options(database: Session) -> tuple[str, ...]:
    # 票据事务已提交；这里另开短事务读缓存的品类列表并立即提交，模型等待期间不占连接。
    categories = recognition_category_options(database)
    database.commit()
    return categories


def _match_candidates(
    database: Session,
    upload_id: UUID,
    actor_id: UUID,
    candidates: list[RecognizedCandidate],
    item_category: str | None,
    category_confidence: float | None,
) -> tuple[RecognizeResponse, float, float]:
    # 与 worker 同口径：match_ms 只计匹配调用本身；persist_ms 覆盖票据
    # 复核（含重查事务）与最终提交，即整段耗时减去 match_ms。
    persist_started = perf_counter()
    _ticket_snapshot(database, upload_id, actor_id)
    match_started = perf_counter()
    matched = match_recognized_candidates(
        database,
        candidates,
        item_category=item_category,
        category_confidence=category_confidence,
    )
    match_ms = (perf_counter() - match_started) * 1000
    database.commit()
    persist_ms = (perf_counter() - persist_started) * 1000 - match_ms
    return (
        RecognizeResponse(
            candidates=matched,
            item_category=item_category,
            category_confidence=category_confidence,
        ),
        match_ms,
        persist_ms,
    )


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
        # 分阶段计时与收件箱 worker 同口径（perf_counter，毫秒）。
        prepare_started = perf_counter()
        ticket = await run_in_threadpool(_ticket_snapshot, database, payload.upload_id, actor_id)
        # 品类列表读取要在持有票据事务时完成并提交，模型调用期间不占连接。
        categories = await run_in_threadpool(_category_options, database)
        prepare_ms = (perf_counter() - prepare_started) * 1000
        cloud_started = perf_counter()
        try:
            image_url = await run_in_threadpool(_recognition_url, cloud, storage, ticket)
        except ObjectNotFound:
            # 登记可能已清理临时图：重查可区分已消费、过期和尚未完成上传。
            await run_in_threadpool(_ticket_snapshot, database, payload.upload_id, actor_id)
            raise HTTPException(409, "图片尚未上传，请先完成文件上传") from None
        cloud_ms = (perf_counter() - cloud_started) * 1000
        # 从云端校验到等待模型期间不持有数据库事务、行锁或连接池连接。
        model_started = perf_counter()
        try:
            result = await vision.recognize_pn(image_url, "image/jpeg", categories=categories)
        except ImageValidationError as error:
            raise HTTPException(422, str(error)) from None
        model_ms = (perf_counter() - model_started) * 1000
        candidates = _normalized_candidates(result)
        item_category, category_confidence = _normalized_categories(result)
        response, match_ms, persist_ms = await run_in_threadpool(
            _match_candidates,
            database,
            payload.upload_id,
            actor_id,
            candidates,
            item_category,
            category_confidence,
        )
        # 只记录毫秒与计数，不含 URL、密钥或模型响应内容；失败路径不打这条。
        # category_count 是传给模型的品类列表长度（与 worker 同名字段）。
        logger.info(
            "recognize.timing prepare_ms=%.0f cloud_ms=%.0f model_ms=%.0f match_ms=%.0f"
            " persist_ms=%.0f candidates=%d category_count=%d",
            prepare_ms,
            cloud_ms,
            model_ms,
            match_ms,
            persist_ms,
            len(candidates),
            len(categories),
        )
        return response
    finally:
        RECOGNITION_SLOTS.release()
