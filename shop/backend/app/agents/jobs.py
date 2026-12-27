"""补全队列仅持有短事务；每次尝试有独立记录，所有提交都验证租约。"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.catalog_task_models import CatalogQueueState
from app.models import PN, AgentJob, AgentRun, AiImageRecovery, PnMergeReservation, now_utc
from app.services.catalog import (
    CATALOG_FIELDS,
    flatten,
    refresh_catalog,
    refresh_search_text,
    research_context,
)
from app.services.cloud_service import is_paused
from app.xgj.listing_description import COPY_REJECTION, customer_copy_excluded

LEASE_SECONDS = 180
FIELDS = (*CATALOG_FIELDS, "specs")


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
        "catalog": research_context(pn),
    }


def enqueue_research(
    session: Session,
    pn: PN,
    *,
    actor_id=None,
    request_id=None,
    capabilities=("text",),
    budget_tokens=None,
    settings=None,
    max_searches=2,
    now=None,
    priority=10,
    retry_of_id=None,
) -> tuple[AgentJob, bool]:
    """只能由显式人工入口调用；缺少来源时拒绝，不能从建档推断授权。"""
    from app.agents.manual_requests import request_manual

    return request_manual(
        session,
        pn,
        actor_id=actor_id,
        request_id=request_id,
        capabilities=capabilities,
        budget_tokens=budget_tokens,
        settings=settings,
        max_searches=max_searches,
        now=now,
        priority=priority,
        retry_of_id=retry_of_id,
    )


@dataclass(frozen=True)
class ResearchClaim:
    id: UUID
    pn_id: UUID
    run_id: UUID
    lease_token: UUID
    attempt: int
    resumed: bool = False
    manual_request_id: UUID | None = None


def claim_research(
    session: Session, threshold: float, *, now=None, pn_ids=None
) -> ResearchClaim | None:
    from app.agents.manual_requests import can_process_request, request_for_job

    # 隔离旧应用遗留队列，绝不补造人工来源。
    legacy = session.scalars(
        select(AgentJob)
        .join(PN, PN.id == AgentJob.pn_id)
        .where(
            AgentJob.kind == "research",
            AgentJob.manual_request_id.is_(None),
            AgentJob.status.in_(["queued", "running"]),
        )
        .order_by(PN.id, AgentJob.id)
        .with_for_update(of=[PN, AgentJob], skip_locked=True)
        .limit(100)
    ).all()
    for old in legacy:
        old.status, old.lease_token, old.locked_until = "paused", None, None
        old.error = "旧自动研究任务已暂停，请人工点击发起新请求"
        for run in session.scalars(
            select(AgentRun).where(
                AgentRun.job_id == old.id, AgentRun.status.in_(["running", "waiting_cloud"])
            )
        ):
            run.status, run.finished_at, run.error = "expired", now or now_utc(), old.error
    session.flush()
    now = now or now_utc()
    threshold = max(0.7, threshold)
    due = or_(
        and_(AgentJob.status == "queued", AgentJob.available_at <= now),
        and_(
            AgentJob.status == "running",
            or_(AgentJob.locked_until <= now, AgentJob.locked_until.is_(None)),
        ),
    )
    waiting_for_cloud = (
        select(AgentRun.id)
        .where(AgentRun.job_id == AgentJob.id, AgentRun.status == "waiting_cloud")
        .exists()
    )
    queue_state = session.scalar(
        select(CatalogQueueState).where(CatalogQueueState.id == 1).with_for_update()
    )
    if queue_state.research_paused:
        return None
    prefer_new = queue_state.claims % 5 != 4
    processable = can_process_request(session)
    if (
        session.scalar(
            select(func.count())
            .select_from(AgentJob)
            .where(
                AgentJob.kind == "research",
                AgentJob.manual_request_id.is_not(None),
                AgentJob.status == "running",
                AgentJob.locked_until > now,
                processable,
            )
        )
        >= 2
    ):
        return None
    cloud_waiting = []
    while True:
        job = session.scalar(
            select(AgentJob)
            .join(PN, PN.id == AgentJob.pn_id)
            .where(
                AgentJob.kind == "research",
                AgentJob.manual_request_id.is_not(None),
                ~AgentJob.id.in_(cloud_waiting),
                processable,
                due,
                PN.merged_into_id.is_(None),
                PN.catalog_active.is_(True),
                PN.id.in_(pn_ids) if pn_ids is not None else True,
                ~PN.id.in_(select(PnMergeReservation.pn_id)),
                ~PN.id.in_(
                    select(AiImageRecovery.pn_id).where(
                        AiImageRecovery.status == "running", AiImageRecovery.locked_until > now
                    )
                ),
            )
            # 云恢复先续完已有尝试，避免被更早的大批新任务排到队尾。
            # 优先级只作用于已通过 due、有效性和互斥检查的任务。
            .order_by(
                waiting_for_cloud.desc(),
                case((AgentJob.priority > 0, 0 if prefer_new else 1), else_=1 if prefer_new else 0),
                AgentJob.available_at,
                AgentJob.created_at,
                AgentJob.id,
            )
            .with_for_update(
                of=[PN, AgentJob],
                skip_locked=True,
            )
            .limit(1)
        )
        if job is None:
            return None
        manual = request_for_job(session, job)
        if manual is None:
            if job.status in {"queued", "running"}:
                cloud_waiting.append(job.id)
            session.flush()
            continue
        if "images" in manual.capabilities and is_paused(session):
            cloud_waiting.append(job.id)
            continue
        # SELECT 的快照可能早于恢复器提交；拿到PN锁后以新语句再次核对。
        if (
            session.scalar(
                select(AiImageRecovery.image_id)
                .where(
                    AiImageRecovery.pn_id == job.pn_id,
                    AiImageRecovery.status == "running",
                    AiImageRecovery.locked_until > (now or now_utc()),
                )
                .limit(1)
            )
            is not None
        ):
            continue
        for previous in session.scalars(
            select(AgentRun).where(
                AgentRun.job_id == job.id,
                AgentRun.status == "running",
            )
        ):
            previous.status = "expired"
            previous.error = "处理进程租约过期，本次结果不会自动写入"
            previous.finished_at = now
        waiting = session.scalar(
            select(AgentRun)
            .where(AgentRun.job_id == job.id, AgentRun.status == "waiting_cloud")
            .order_by(AgentRun.attempt.desc())
            .limit(1)
        )
        if job.attempts >= 3 and waiting is None:
            manual.status = "failed"
            job.status = "failed"
            job.error = "补全任务多次失败或租约过期，已停止自动重试"
            job.finished_at = now
            job.lease_token = None
            job.locked_until = None
            pn = session.get(PN, job.pn_id)
            if "text" in manual.capabilities and pn.fill_status != "confirmed":
                pn.fill_status = "needs_review"
            session.flush()
            continue
        pn = session.get(PN, job.pn_id)
        queue_state.claims = (queue_state.claims + 1) % 5
        manual.status = "running"
        job.status = "running"
        if waiting is None:
            job.attempts += 1
        job.lease_token = uuid4()
        job.locked_until = now + timedelta(seconds=LEASE_SECONDS)
        job.started_at = now
        job.finished_at = None
        job.error = None
        if waiting is not None:
            waiting.status = "running"
            waiting.error = None
            waiting.finished_at = None
            session.flush()
            return ResearchClaim(
                job.id,
                pn.id,
                waiting.id,
                job.lease_token,
                job.attempts,
                resumed=True,
                manual_request_id=manual.request_id,
            )
        previous = session.scalar(
            select(AgentRun)
            .where(AgentRun.job_id == job.id, AgentRun.status.in_(["failed", "expired"]))
            .order_by(AgentRun.attempt.desc())
            .limit(1)
        )
        run = AgentRun(
            job_id=job.id,
            pn_id=pn.id,
            attempt=job.attempts,
            threshold=threshold,
            pn_revision=previous.pn_revision
            if previous and previous.result.get("_checkpoint")
            else pn.ai_revision,
            # 旧结果只能沿原资料基线续跑，不能用当前快照为旧衍生文案重新背书。
            snapshot=dict(previous.snapshot)
            if previous and previous.result.get("_checkpoint")
            else snapshot(pn),
            result=dict(previous.result) if previous and previous.result.get("_checkpoint") else {},
            steps=list(previous.steps) if previous and previous.result.get("_checkpoint") else [],
            cost_tokens=previous.cost_tokens
            if previous and previous.result.get("_checkpoint")
            else 0,
        )
        session.add(run)
        session.flush()
        return ResearchClaim(
            job.id,
            pn.id,
            run.id,
            job.lease_token,
            job.attempts,
            manual_request_id=manual.request_id,
        )


def owned_research(session: Session, claim: ResearchClaim, *, now=None):
    pn = session.scalar(
        select(PN)
        .where(PN.id == claim.pn_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        pn is None
        or not pn.catalog_active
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
    from app.agents.manual_requests import cancel_job, request_for_job

    manual = request_for_job(session, job, claim=claim)
    if manual is None:
        return None
    if session.scalar(select(CatalogQueueState.research_paused).where(CatalogQueueState.id == 1)):
        cancel_job(session, job, manual, "研究已紧急暂停，本次人工请求已取消；已有结果保留")
        return None
    run = session.get(AgentRun, claim.run_id)
    if run is None or run.job_id != job.id or run.pn_id != pn.id:
        return None
    return pn, job, run


def renew_research(session: Session, claim: ResearchClaim, *, now=None):
    owned = owned_research(session, claim, now=now)
    if owned is None:
        return False
    owned[1].locked_until = (now or now_utc()) + timedelta(seconds=LEASE_SECONDS)
    return True


def defer_research(session, claim, error, *, now=None):
    """云中断保留同一 run/attempt，释放租约；重复或迟到提交不生效。"""
    owned = owned_research(session, claim, now=now)
    if owned is None:
        return False
    _, job, run = owned
    now = now or now_utc()
    run.status = "waiting_cloud"
    run.error = str(error)
    run.finished_at = now
    run.steps = [
        *run.steps,
        {
            "node": "wait_cloud",
            "output": {"reason_code": error.reason_code, "attempt_preserved": True},
        },
    ]
    job.status = "queued"
    job.error = str(error)
    job.available_at = now
    job.finished_at = None
    job.lease_token = None
    job.locked_until = None
    return True


def fail_research(
    session: Session, claim: ResearchClaim, message: str, *, now=None, terminal=False
):
    owned = owned_research(session, claim, now=now)
    if owned is None:
        return False
    pn, job, run = owned
    now = now or now_utc()
    run.status = "failed"
    run.error = message[:500]
    run.finished_at = now
    job.error = message[:500]
    job.priority = 0  # 普通失败重试回到公平历史队列，不持续抢占新建任务。
    job.lease_token = None
    job.locked_until = None
    if terminal or job.attempts >= 3:
        from app.models import ManualResearchRequest

        session.get(ManualResearchRequest, job.manual_request_id).status = "failed"
        job.status = "failed"
        job.finished_at = now
    else:
        job.status = "queued"
        job.available_at = now + timedelta(seconds=5 * 2 ** (job.attempts - 1))
    from app.models import ManualResearchRequest

    if (
        "text" in session.get(ManualResearchRequest, job.manual_request_id).capabilities
        and pn.fill_status != "confirmed"
    ):
        pn.fill_status = "needs_review"
    return True


def _catalog_changed_during_run(pn: PN, run: AgentRun) -> bool:
    """文案依赖全部参数；本次补全自己的字段不算外部变更。"""
    before = flatten(run.snapshot.get("catalog", {}).get("fields", {}))
    after = flatten({**{key: getattr(pn, key) for key in CATALOG_FIELDS}, "specs": pn.specs})
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        source = pn.field_sources.get(key, {})
        if source.get("source") == "ai" and source.get("run_id") == str(run.id):
            continue
        return True
    return False


def _recheck_copy(item: dict) -> dict:
    # 暂停在图片导入阶段的老任务不会重跑评分。仅降级不合规候选，保留原断点与来源。
    if (
        item["field"] in FIELDS
        or not item["eligible"]
        or not customer_copy_excluded(str(item["value"]))
    ):
        return item
    return {
        **item,
        "eligible": False,
        "adjustments": [*item.get("adjustments", []), COPY_REJECTION],
    }


def apply_fields(session: Session, claim: ResearchClaim, result: dict, *, complete: bool = True):
    owned = owned_research(session, claim)
    if owned is None:
        return False
    pn, job, run = owned
    from app.models import ManualResearchRequest

    capabilities = session.get(ManualResearchRequest, job.manual_request_id).capabilities
    old_skus = [(sku.id, sku.title, sku.description) for sku in pn.skus]
    refresh_catalog(session, pn)
    applied, skipped = [], []
    confidences = []
    skus = {sku.grade: sku for sku in pn.skus}
    changed_catalog = _catalog_changed_during_run(pn, run)
    result = {**result, "fields": [_recheck_copy(item) for item in result.get("fields", [])]}
    for item in result["fields"]:
        name = item["field"]
        if "text" not in capabilities:
            skipped.append(name)
            continue
        if not item["eligible"] or not item["confidence"] > max(0.7, run.threshold):
            skipped.append(name)
            continue
        if name in FIELDS:
            current = flatten(
                {**{key: getattr(pn, key) for key in CATALOG_FIELDS}, "specs": pn.specs}
            )
            proposed = flatten({name: item["value"]})
            accepted = {}
            for key, value in proposed.items():
                # 提交时再检查最新人工锁、上游/Excel值及未决冲突；AI仅补缺。
                if (
                    pn.ai_field_revisions.get(key, 0)
                    or pn.field_sources.get(key, {}).get("source") == "manual"
                    or (isinstance(value, str) and not value.strip())
                    or (key.startswith("specs.") and pn.ai_field_revisions.get("specs", 0))
                    or key in pn.source_conflicts
                    or current.get(key) not in (None, "", {}, [])
                ):
                    continue
                accepted[key] = value
            if accepted:
                ai = {**pn.ai_catalog}
                specs = {**ai.get("specs", {})}
                evidence = {**ai.get("_sources", {})}
                for key, value in accepted.items():
                    evidence[key] = {
                        "source_urls": item.get("source_urls", []),
                        "confidence": item["confidence"],
                        "run_id": str(run.id),
                    }
                    if key.startswith("specs."):
                        specs[key[6:]] = value
                    else:
                        ai[key] = value
                if specs:
                    ai["specs"] = specs
                ai["_sources"] = evidence
                pn.ai_catalog = ai
                refresh_catalog(session, pn)
            elif name in run.result.get("applied_fields", []):
                # 文字阶段已经提交；图片阶段回写不得把成功字段改为“跳过”。
                applied.append(name)
                confidences.append(item["confidence"])
                continue
            else:
                skipped.append(name)
                continue
        else:
            # 模型运行时人工或上游改变了参数，不提交仍引用旧参数的衍生文案。
            if changed_catalog:
                skipped.append(name)
                continue
            grade, key = name.split("_", 1)
            if pn.ai_field_revisions.get(name, 0) or getattr(skus[grade], key) not in (None, ""):
                if name in run.result.get("applied_fields", []):
                    applied.append(name)
                    confidences.append(item["confidence"])
                else:
                    skipped.append(name)
                continue
            setattr(skus[grade], key, item["value"])
            skus[grade].desc_status = "ai_filled"
            skus[grade].desc_confidence = item["confidence"]
        applied.append(name)
        confidences.append(item["confidence"])
    if old_skus != [(sku.id, sku.title, sku.description) for sku in pn.skus]:
        pn.catalog_revision = (pn.catalog_revision or 0) + 1
    refresh_search_text(pn)
    review = (
        bool(pn.source_conflicts)
        or not result.get("fields")
        or any(not item["eligible"] for item in result.get("fields", []))
        or any(not item["eligible"] for item in result.get("images", []))
        or any(item.get("status") == "failed" for item in result.get("image_results", []))
    )
    if "text" in capabilities and pn.fill_status != "confirmed":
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
    from app.models import ManualResearchRequest

    session.get(ManualResearchRequest, job.manual_request_id).status = "done"
    job.status = "done"
    job.error = None
    job.finished_at = run.finished_at
    job.lease_token = None
    job.locked_until = None
    return True


def retry_research(session, pn, actor_job_id, **manual):
    """新的人工请求引用原失败记录，历史运行不伪造人工身份。"""
    return enqueue_research(session, pn, retry_of_id=actor_job_id, **manual)
