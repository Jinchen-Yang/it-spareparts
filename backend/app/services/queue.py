"""PostgreSQL 短事务任务队列；数据库租约防止崩溃和旧 worker 提交。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models import PN, AgentJob, BundleRequest, Image, PnMergeReservation, now_utc
from app.services.cloud_service import is_paused

MAX_ATTEMPTS = 3
LEASE_SECONDS = 120


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    pn_id: UUID
    image_id: UUID | None
    lease_token: UUID
    attempts: int
    kind: str = "thumbnail"


def enqueue_thumbnail(session: Session, image: Image) -> AgentJob:
    """调用方先锁 PN，并将图片和任务一起提交；本方法不提交事务。"""
    job = session.scalar(
        select(AgentJob).where(AgentJob.kind == "thumbnail", AgentJob.image_id == image.id)
    )
    if job is None:
        job = AgentJob(kind="thumbnail", pn_id=image.pn_id, image_id=image.id)
        session.add(job)
        image.thumbnail_status = "pending"
    elif job.status in {"failed", "done"} and image.thumbnail_status != "ready":
        # 用户显式重新上传软删除图片时，可以复用原图并重新生成缩略图。
        job.status = "queued"
        job.attempts = 0
        job.error = None
        job.available_at = now_utc()
        job.finished_at = None
        job.started_at = None
        job.lease_token = None
        job.locked_until = None
        image.thumbnail_status = "pending"
    return job


def _failed_image(session: Session, job: AgentJob) -> None:
    image = session.get(Image, job.image_id) if job.kind == "thumbnail" and job.image_id else None
    if image is not None and image.status != "deleted":
        image.thumbnail_status = "failed"


def claim_job(
    session: Session, *, now: datetime | None = None, lease_seconds: int = LEASE_SECONDS
) -> ClaimedJob | None:
    """在调用方的短事务中领取一个已支持的图片任务；未知 kind 留给后续处理器。"""
    if is_paused(session):
        return None
    now = now or now_utc()
    if lease_seconds <= 0:
        raise ValueError("任务租约时间必须大于零")
    due = or_(
        and_(AgentJob.status == "queued", AgentJob.available_at <= now),
        and_(
            AgentJob.status == "running",
            or_(AgentJob.locked_until <= now, AgentJob.locked_until.is_(None)),
        ),
    )
    while True:
        # 同时 SKIP LOCKED 锁 PN 和任务，和图库写操作的 PN 锁保持一致。
        # 跳过正在操作的 PN，不把图片处理放在持锁期间。
        job = session.scalar(
            select(AgentJob)
            .join(PN, PN.id == AgentJob.pn_id)
            .where(
                AgentJob.kind.in_(("thumbnail", "bundle")),
                due,
                PN.merged_into_id.is_(None),
                ~PN.id.in_(select(PnMergeReservation.pn_id)),
            )
            .order_by(AgentJob.available_at, AgentJob.created_at, AgentJob.id)
            .with_for_update(skip_locked=True, of=[PN, AgentJob])
            .limit(1)
        )
        if job is None:
            return None
        if job.attempts >= MAX_ATTEMPTS:
            # 第三次处理崩溃也会到达终态，不能永久留在 running。
            job.status = "failed"
            job.error = (
                "bundle_failed"
                if job.kind == "bundle"
                else "任务多次失败或租约过期，已停止自动重试"
            )
            job.finished_at = now
            job.updated_at = now
            job.lease_token = None
            job.locked_until = None
            _failed_image(session, job)
            session.flush()
            continue
        image = session.get(Image, job.image_id) if job.kind == "thumbnail" else None
        if job.kind == "thumbnail" and (image is None or image.status == "deleted"):
            job.status = "done"
            job.error = None
            job.finished_at = now
            job.updated_at = now
            job.lease_token = None
            job.locked_until = None
            session.flush()
            continue
        job.status = "running"
        job.attempts += 1
        job.lease_token = uuid4()
        job.locked_until = now + timedelta(seconds=lease_seconds)
        job.started_at = now
        job.updated_at = now
        job.finished_at = None
        job.error = None
        if image is not None:
            image.thumbnail_status = "pending"
        session.flush()
        return ClaimedJob(job.id, job.pn_id, job.image_id, job.lease_token, job.attempts, job.kind)


def _owned_job(session: Session, claim: ClaimedJob, now: datetime | None) -> AgentJob | None:
    # 先锁 PN 再锁任务；API、worker 完成和重试都遵守同一个锁顺序。
    pn = session.scalar(
        select(PN)
        .where(PN.id == claim.pn_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        pn is None
        or pn.merged_into_id is not None
        or session.get(PnMergeReservation, pn.id) is not None
    ):
        return None
    job = session.scalar(
        select(AgentJob)
        .where(
            AgentJob.id == claim.id,
            AgentJob.status == "running",
            AgentJob.lease_token == claim.lease_token,
        )
        .with_for_update()
    )
    # 锁等待可能跨过租约期限；拿到全部锁后再看时钟，测试可显式传入时间。
    if job is None or job.locked_until is None or job.locked_until <= (now or now_utc()):
        return None
    return job


def renew_lease(
    session: Session,
    claim: ClaimedJob,
    *,
    now: datetime | None = None,
    lease_seconds: int = LEASE_SECONDS,
) -> bool:
    job = _owned_job(session, claim, now)
    if job is None:
        return False
    now = now or now_utc()
    job.locked_until = now + timedelta(seconds=lease_seconds)
    job.updated_at = now
    return True


def complete_job(
    session: Session,
    claim: ClaimedJob,
    thumb_key: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    job = _owned_job(session, claim, now)
    if job is None:
        return False
    now = now or now_utc()
    image = session.get(Image, claim.image_id)
    if image is not None and image.status != "deleted" and thumb_key is not None:
        image.thumb_key = thumb_key
        image.thumbnail_status = "ready"
    elif (
        image is not None
        and image.status != "deleted"
        and not (image.thumbnail_status == "ready" and image.thumb_key)
    ):
        # worker 读到删除状态后，用户可能已恢复图片；持 PN 锁重新判断，不能留下
        # active + pending + done。此次未处理原图，不消耗真正的失败重试预算。
        image.thumbnail_status = "pending"
        job.status = "queued"
        job.attempts = max(0, job.attempts - 1)
        job.available_at = now
        job.started_at = None
        job.finished_at = None
        job.updated_at = now
        job.error = None
        job.lease_token = None
        job.locked_until = None
        return True
    # 处理中被删除的图片不复活，也不重新挂回 PN。
    job.status = "done"
    job.finished_at = now
    job.updated_at = now
    job.error = None
    job.lease_token = None
    job.locked_until = None
    return True


def defer_job(session, claim, error, *, now=None):
    job = _owned_job(session, claim, now)
    if job is None:
        return False
    now = now or now_utc()
    job.status = "queued"
    job.attempts = max(0, job.attempts - 1)
    job.error = str(error)
    job.available_at = now
    job.finished_at = None
    job.started_at = None
    job.lease_token = None
    job.locked_until = None
    if job.kind == "bundle":
        bundle = session.scalar(
            select(BundleRequest).where(BundleRequest.job_id == job.id).with_for_update()
        )
        if bundle is not None:
            bundle.deadline_at = None
    return True


def fail_job(
    session: Session,
    claim: ClaimedJob,
    error: str,
    *,
    now: datetime | None = None,
    permanent: bool = False,
) -> bool:
    job = _owned_job(session, claim, now)
    if job is None:
        return False
    now = now or now_utc()
    job.error = error[:500]
    job.updated_at = now
    job.lease_token = None
    job.locked_until = None
    image = session.get(Image, claim.image_id) if job.kind == "thumbnail" else None
    if job.kind == "thumbnail" and (image is None or image.status == "deleted"):
        job.status = "done"
        job.finished_at = now
    elif permanent or job.attempts >= MAX_ATTEMPTS:
        job.status = "failed"
        job.finished_at = now
        _failed_image(session, job)
    else:
        job.status = "queued"
        job.available_at = now + timedelta(seconds=5 * 2 ** (job.attempts - 1))
        if image is not None:
            image.thumbnail_status = "pending"
    return True


def complete_bundle(
    session: Session,
    claim: ClaimedJob,
    bundle_id: UUID,
    archives: list[dict],
    *,
    now: datetime | None = None,
) -> bool:
    job = _owned_job(session, claim, now)
    if job is None or job.kind != "bundle":
        return False
    bundle = session.get(BundleRequest, bundle_id)
    if bundle is None or bundle.job_id != job.id:
        return False
    now = now or now_utc()
    if bundle.created_at + timedelta(days=1) <= now:
        job.status = "failed"
        job.error = "bundle_expired"
    else:
        bundle.archives = archives
        bundle.expires_at = bundle.created_at + timedelta(days=1)
        job.status = "done"
        job.error = None
    job.finished_at = now
    job.updated_at = now
    job.lease_token = None
    job.locked_until = None
    return True
