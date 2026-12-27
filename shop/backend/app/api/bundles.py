"""导出请求只保存图库快照；生成文件和下载均在数据库事务外完成。"""

import hashlib
import json
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import and_, func, or_, select, text

from app.auth import AuthDep, SessionDep
from app.bundle_schemas import (
    BUNDLE_ERRORS,
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_IMAGES,
    BundleArchive,
    BundleCreate,
    BundleLimits,
    BundleOptions,
    BundleResponse,
    Grade,
)
from app.config import Settings
from app.models import PN, AgentJob, BundleRequest, Image, now_utc
from app.services.gallery import StorageDep, check_revision, lock_pn
from app.services.storage import Storage

router = APIRouter(tags=["图片导出"])
BUNDLE_CREATE_LOCK_KEY = 867042810012
MAX_USER_ACTIVE_BUNDLES = 2
MAX_ACTIVE_BUNDLES = 100
DOWNLOAD_SECONDS = 900


def watermark_available(settings: Settings) -> bool:
    # 应用端不读取字体文件；实际字体与覆盖字符由独立云端在任务执行时校验。
    return bool(settings.watermark_text.strip())


def _image_conditions(pn_id: UUID, grade: Grade, image_ids: list[UUID] | None = None):
    conditions = [Image.pn_id == pn_id, Image.status == "gallery"]
    if grade == "good":
        conditions.append(Image.is_defect.is_(False))
    if image_ids is not None:
        conditions.append(Image.id.in_(image_ids))
    return conditions


def _serialize_bundle(bundle: BundleRequest, job: AgentJob, storage: Storage) -> BundleResponse:
    # 调用方必须已经提交或关闭只读事务，签名过程不占数据库连接。
    now = now_utc()
    if (
        bundle.expires_at is not None and bundle.expires_at <= now
    ) or bundle.created_at + timedelta(days=1) <= now:
        raise HTTPException(410, "导出文件已过期，请重新创建打包请求")
    archives = []
    if job.status == "done":
        if bundle.expires_at is None or not bundle.archives:
            raise HTTPException(503, "导出结果尚不可用，请稍后重试")
        seconds = min(DOWNLOAD_SECONDS, int((bundle.expires_at - now).total_seconds()))
        if seconds < 1:
            raise HTTPException(410, "导出文件已过期，请重新创建打包请求")
        archives = [
            BundleArchive(
                part=item["part"],
                filename=item["filename"],
                image_count=item["image_count"],
                bytes=item["bytes"],
                url=storage.signed_get(
                    item["oss_key"],
                    expires_in=seconds,
                    download_filename=item["filename"],
                ),
                expires_at=now + timedelta(seconds=seconds),
            )
            for item in bundle.archives
        ]
    return BundleResponse(
        id=bundle.id,
        pn_id=bundle.pn_id,
        grade=bundle.grade,
        gallery_revision=bundle.gallery_revision,
        watermark=bundle.watermark,
        status=job.status,
        image_count=bundle.image_count,
        total_bytes=bundle.total_bytes,
        archives=archives,
        error=(
            BUNDLE_ERRORS.get(job.error, BUNDLE_ERRORS["bundle_failed"])
            if job.status == "failed"
            else None
        ),
        expires_at=bundle.expires_at,
    )


@router.get("/pn/{pn_id}/bundle", response_model=BundleOptions)
def bundle_options(
    pn_id: UUID, request: Request, database: SessionDep, auth: AuthDep, grade: Grade = "good"
):
    pn = database.get(PN, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    count, total_bytes = database.execute(
        select(func.count(Image.id), func.coalesce(func.sum(Image.bytes), 0)).where(
            *_image_conditions(pn_id, grade)
        )
    ).one()
    revision = pn.gallery_revision
    database.commit()
    return BundleOptions(
        pn_id=pn_id,
        grade=grade,
        gallery_revision=revision,
        image_count=count,
        total_bytes=total_bytes,
        watermark_available=watermark_available(request.app.state.settings),
    )


@router.post("/pn/{pn_id}/bundle", response_model=BundleResponse, status_code=202)
def create_bundle(
    pn_id: UUID,
    payload: BundleCreate,
    request: Request,
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    actor_id = auth.user.id
    settings = request.app.state.settings
    # 空水印配置不妨碍原图打包；字体仅由云处理端校验。
    database.commit()
    if payload.watermark and not watermark_available(settings):
        raise HTTPException(503, "水印文字尚未配置，请关闭水印或联系管理员")
    watermark_text = settings.watermark_text.strip() if payload.watermark else ""
    # 所有请求创建共享短锁，使去重和用户/全局队列限额在并发下仍然成立。
    database.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BUNDLE_CREATE_LOCK_KEY})
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                str(actor_id),
                str(pn_id),
                payload.expected_revision,
                payload.grade,
                watermark_text,
                sorted(str(value) for value in payload.image_ids)
                if payload.image_ids is not None
                else None,
            ],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    now = now_utc()
    # 即使已有相同快照，也先阻止向合并中的 PN 发起写请求；旧结果仍可从任务地址读取。
    pn = lock_pn(database, pn_id)
    existing = database.execute(
        select(BundleRequest, AgentJob)
        .join(AgentJob, AgentJob.id == BundleRequest.job_id)
        .where(
            BundleRequest.user_id == actor_id,
            BundleRequest.fingerprint == fingerprint,
            BundleRequest.created_at > now - timedelta(days=1),
            or_(
                AgentJob.status.in_(("queued", "running")),
                and_(AgentJob.status == "done", BundleRequest.expires_at > now),
            ),
        )
        .order_by(BundleRequest.created_at.desc())
        .limit(1)
    ).one_or_none()
    if existing is not None:
        bundle, job = existing
        database.commit()
        return _serialize_bundle(bundle, job, storage)
    check_revision(pn, payload.expected_revision)
    conditions = _image_conditions(pn_id, payload.grade, payload.image_ids)
    count, total_bytes = database.execute(
        select(func.count(Image.id), func.coalesce(func.sum(Image.bytes), 0)).where(*conditions)
    ).one()
    if payload.image_ids is not None and count != len(payload.image_ids):
        raise HTTPException(422, "所选图片不属于当前好坏件图库，请刷新后重新选择")
    if count == 0:
        raise HTTPException(422, "当前好坏件视图没有可导出的图片")
    if count > MAX_BUNDLE_IMAGES or total_bytes > MAX_BUNDLE_BYTES:
        raise HTTPException(
            413,
            {
                "message": "单次导出最多 1000 张、1 GiB，请勾选图片分批下载",
                "limits": BundleLimits().model_dump(),
            },
        )
    images = database.scalars(
        select(Image).where(*conditions).order_by(Image.sort_order, Image.created_at, Image.id)
    ).all()
    active = [AgentJob.kind == "bundle", AgentJob.status.in_(("queued", "running"))]
    active_total = database.scalar(select(func.count()).select_from(AgentJob).where(*active))
    active_user = database.scalar(
        select(func.count())
        .select_from(BundleRequest)
        .join(AgentJob, AgentJob.id == BundleRequest.job_id)
        .where(BundleRequest.user_id == actor_id, *active)
    )
    if active_total >= MAX_ACTIVE_BUNDLES or active_user >= MAX_USER_ACTIVE_BUNDLES:
        raise HTTPException(429, "打包任务较多，请等待已有任务完成", headers={"Retry-After": "5"})
    manifest = [
        {
            "image_id": str(image.id),
            "oss_key": image.oss_key,
            "sha256": image.sha256,
            "bytes": image.bytes,
            "content_type": image.content_type,
            "filename": image.filename,
            "source": image.source,
            "is_defect": image.is_defect,
            "position": position,
        }
        for position, image in enumerate(images, start=1)
    ]
    job = AgentJob(kind="bundle", pn_id=pn_id)
    database.add(job)
    database.flush()
    bundle = BundleRequest(
        job_id=job.id,
        user_id=actor_id,
        pn_id=pn_id,
        pn_display=pn.pn_display,
        grade=payload.grade,
        gallery_revision=pn.gallery_revision,
        watermark=payload.watermark,
        watermark_text=watermark_text,
        fingerprint=fingerprint,
        image_count=count,
        total_bytes=total_bytes,
        images=manifest,
    )
    database.add(bundle)
    database.commit()
    return _serialize_bundle(bundle, job, storage)


@router.get("/bundles/{bundle_id}", response_model=BundleResponse)
def get_bundle(bundle_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    result = database.execute(
        select(BundleRequest, AgentJob)
        .join(AgentJob, AgentJob.id == BundleRequest.job_id)
        .where(BundleRequest.id == bundle_id)
    ).one_or_none()
    if result is None:
        raise HTTPException(404, "打包请求不存在")
    bundle, job = result
    if bundle.user_id != auth.user.id:
        raise HTTPException(403, "不能查看其他账号的打包请求")
    database.commit()
    return _serialize_bundle(bundle, job, storage)
