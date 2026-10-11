"""补全队列仅持有短事务；每次尝试有独立记录，所有提交都验证租约。"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models import PN, AgentJob, AgentRun, PnMergeReservation, now_utc
from app.services.alias_guard import assert_pn_writable

LEASE_SECONDS = 180
FIELDS = ("brand", "category_major", "category_minor", "summary", "specs")


def record_manual_fields(pn: PN, fields: list[str]) -> None:
    if not fields:
        return
    pn.ai_revision = (pn.ai_revision or 0) + 1
    pn.ai_field_revisions = {
        **(pn.ai_field_revisions or {}),
        **dict.fromkeys(fields, pn.ai_revision),
    }


def snapshot(pn: PN) -> dict:
    fields = {name: getattr(pn, name) for name in FIELDS}
    for sku in pn.skus:
        fields[f"{sku.grade}_title"] = sku.title
        fields[f"{sku.grade}_description"] = sku.description
    return {
        "fields": fields,
        "manual_revisions": dict(pn.ai_field_revisions),
        "gallery_revision": pn.gallery_revision,
        "has_image": pn.has_image,
    }


def enqueue_research(session: Session, pn: PN, *, now=None) -> tuple[AgentJob, bool]:
    """调用方必须持 PN 锁（新 PN 先 flush）；创建与入队在同一事务。"""
    assert_pn_writable(session, pn)
    now = now or now_utc()
    job = session.scalar(
        select(AgentJob)
        .where(
            AgentJob.pn_id == pn.id,
            AgentJob.kind == "research",
            or_(
                AgentJob.created_at > now - timedelta(hours=24),
                AgentJob.status.in_(["queued", "running"]),
            ),
        )
        .order_by(AgentJob.created_at.desc())
        .limit(1)
    )
    if job is not None:
        return job, False
    job = AgentJob(kind="research", pn_id=pn.id, created_at=now, available_at=now)
    session.add(job)
    session.flush()
    return job, True


@dataclass(frozen=True)
class ResearchClaim:
    id: UUID
    pn_id: UUID
    run_id: UUID
    lease_token: UUID
    attempt: int


def claim_research(session: Session, threshold: float, *, now=None) -> ResearchClaim | None:
    now = now or now_utc()
    due = or_(
        and_(AgentJob.status == "queued", AgentJob.available_at <= now),
        and_(
            AgentJob.status == "running",
            or_(AgentJob.locked_until <= now, AgentJob.locked_until.is_(None)),
        ),
    )
    while True:
        job = session.scalar(
            select(AgentJob)
            .join(PN, PN.id == AgentJob.pn_id)
            .where(
                AgentJob.kind == "research",
                due,
                PN.merged_into_id.is_(None),
                ~PN.id.in_(select(PnMergeReservation.pn_id)),
            )
            .order_by(AgentJob.available_at, AgentJob.created_at, AgentJob.id)
            .with_for_update(
                of=[PN, AgentJob],
                skip_locked=True,
            )
            .limit(1)
        )
        if job is None:
            return None
        for previous in session.scalars(
            select(AgentRun).where(
                AgentRun.job_id == job.id,
                AgentRun.status == "running",
            )
        ):
            previous.status = "expired"
            previous.error = "处理进程租约过期，本次结果不会自动写入"
            previous.finished_at = now
        if job.attempts >= 3:
            job.status = "failed"
            job.error = "补全任务多次失败或租约过期，已停止自动重试"
            job.finished_at = now
            job.lease_token = None
            job.locked_until = None
            pn = session.get(PN, job.pn_id)
            if pn.fill_status != "confirmed":
                pn.fill_status = "needs_review"
            session.flush()
            continue
        pn = session.get(PN, job.pn_id)
        job.status = "running"
        job.attempts += 1
        job.lease_token = uuid4()
        job.locked_until = now + timedelta(seconds=LEASE_SECONDS)
        job.started_at = now
        job.finished_at = None
        job.error = None
        run = AgentRun(
            job_id=job.id,
            pn_id=pn.id,
            attempt=job.attempts,
            threshold=threshold,
            pn_revision=pn.ai_revision,
            snapshot=snapshot(pn),
        )
        session.add(run)
        session.flush()
        return ResearchClaim(job.id, pn.id, run.id, job.lease_token, job.attempts)


def owned_research(session: Session, claim: ResearchClaim, *, now=None):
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
        .execution_options(populate_existing=True)
    )
    if job is None or job.locked_until is None or job.locked_until <= (now or now_utc()):
        return None
    return pn, job, session.get(AgentRun, claim.run_id)


def renew_research(session: Session, claim: ResearchClaim, *, now=None):
    owned = owned_research(session, claim, now=now)
    if owned is None:
        return False
    owned[1].locked_until = (now or now_utc()) + timedelta(seconds=LEASE_SECONDS)
    return True


def fail_research(session: Session, claim: ResearchClaim, message: str, *, now=None):
    owned = owned_research(session, claim, now=now)
    if owned is None:
        return False
    pn, job, run = owned
    now = now or now_utc()
    run.status = "failed"
    run.error = message[:500]
    run.finished_at = now
    job.error = message[:500]
    job.lease_token = None
    job.locked_until = None
    if job.attempts >= 3:
        job.status = "failed"
        job.finished_at = now
    else:
        job.status = "queued"
        job.available_at = now + timedelta(seconds=5 * 2 ** (job.attempts - 1))
    if pn.fill_status != "confirmed":
        pn.fill_status = "needs_review"
    return True


def apply_fields(session: Session, claim: ResearchClaim, result: dict, *, complete: bool = True):
    owned = owned_research(session, claim)
    if owned is None:
        return False
    pn, job, run = owned
    applied, skipped = [], []
    confidences = []
    skus = {sku.grade: sku for sku in pn.skus}
    for item in result.get("fields", []):
        name = item["field"]
        # 人工确认优先，包括新建 PN 时提供的非空字段，其他空字段仍可单独补全。
        if pn.ai_field_revisions.get(name, 0) or not item["eligible"]:
            skipped.append(name)
            continue
        if name in FIELDS:
            setattr(pn, name, item["value"])
        else:
            grade, key = name.split("_", 1)
            setattr(skus[grade], key, item["value"])
            skus[grade].desc_status = "ai_filled"
            skus[grade].desc_confidence = item["confidence"]
        applied.append(name)
        confidences.append(item["confidence"])
    review = (
        not result.get("fields")
        or any(not item["eligible"] for item in result.get("fields", []))
        or any(not item["eligible"] for item in result.get("images", []))
        or any(item.get("status") == "failed" for item in result.get("image_results", []))
    )
    if pn.fill_status != "confirmed":
        pn.fill_status = "needs_review" if review else "ai_filled"
        pn.confidence = min(confidences) if confidences else None
    pn.updated_at = now_utc()
    run.result = {
        **run.result,
        **result,
        "applied_fields": applied,
        "skipped_fields": skipped,
        "missing_image": not pn.has_image,
    }
    if not complete:
        return True
    run.status = "done"
    run.finished_at = now_utc()
    job.status = "done"
    job.error = None
    job.finished_at = run.finished_at
    job.lease_token = None
    job.locked_until = None
    return True
