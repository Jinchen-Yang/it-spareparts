"""把人工来源、幂等与阶段额度集中在研究执行入口。"""

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException
from sqlalchemy import select, text

from app.agents.contracts import ResearchBudgetExceeded, ResearchError, ResearchStopped
from app.config import get_settings
from app.models import PN, AgentJob, AuditLog, ManualResearchRequest, User, now_utc
from app.people import active_person, eligible
from app.services.alias_guard import assert_pn_writable

_execution = ContextVar("manual_research_execution", default=None)


def request_manual(
    session,
    pn,
    *,
    actor_id,
    request_id,
    capabilities,
    budget_tokens=None,
    settings=None,
    max_searches=2,
    retry_of_id=None,
    now=None,
    priority=10,
):
    if not actor_id or not request_id:
        raise HTTPException(403, "研究只能由登录员工明确点击发起")
    capabilities = sorted(set(capabilities))
    if not capabilities or set(capabilities) - {"text", "images"}:
        raise HTTPException(422, "请选择补文字或找图片")
    if not 1 <= max_searches <= 2:
        raise HTTPException(422, "研究额度无效")
    # 同键跨 PN/账号也串行校验；摘要只用于锁命名，最终以完整 UUID/正文校验。
    key = int.from_bytes(hashlib.sha256(request_id.bytes).digest()[:8], "big", signed=True)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    previous = session.get(ManualResearchRequest, request_id)
    # 客户端预算在所有入口均忽略；重放沿原快照，兼容 #44 已含预算的摘要。
    budget_tokens = (
        previous.budget_tokens if previous else (settings or get_settings()).research_budget_tokens
    )
    body = {
        "actor_id": str(actor_id),
        "pn_id": str(pn.id),
        "capabilities": capabilities,
        "budget_tokens": budget_tokens,
        "max_searches": max_searches,
        "retry_of_id": str(retry_of_id) if retry_of_id else None,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    if previous is not None:
        if previous.body_hash != digest:
            raise HTTPException(409, "同一人工请求的商品、操作人、能力或重试参数已变化")
        return session.scalar(
            select(AgentJob).where(AgentJob.manual_request_id == request_id)
        ), False
    pn = session.scalar(
        select(PN).where(PN.id == pn.id).with_for_update().execution_options(populate_existing=True)
    )
    assert_pn_writable(session, pn)
    if not pn.catalog_active:
        raise HTTPException(409, "该编号仅作为下单 PN 留档，请打开对应实收商品")
    actor = session.scalar(
        select(User)
        .where(User.id == actor_id, active_person(session))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if actor is None or not actor.active:
        raise HTTPException(403, "仅有效员工可以请求研究")
    active = session.scalar(
        select(ManualResearchRequest.request_id)
        .join(AgentJob, AgentJob.manual_request_id == ManualResearchRequest.request_id)
        .where(
            ManualResearchRequest.status.in_(["queued", "running"]),
            AgentJob.status.in_(["queued", "running"]),
            (ManualResearchRequest.actor_id == actor_id) | (ManualResearchRequest.pn_id == pn.id),
            ManualResearchRequest.capabilities.contains(capabilities[:1])
            if len(capabilities) == 1
            else True,
        )
        .limit(1)
    )
    if active is not None:
        raise HTTPException(409, "操作人或该 PN 已有相同能力的人工研究请求，请等待完成")
    if retry_of_id:
        old = session.get(AgentJob, retry_of_id)
        if (
            old is None
            or old.pn_id != pn.id
            or old.kind != "research"
            or old.status not in {"failed", "paused"}
        ):
            raise HTTPException(409, "仅失败或已暂停的研究任务可以人工重试")
        if session.scalar(select(AgentJob.id).where(AgentJob.retry_of_id == retry_of_id)):
            raise HTTPException(409, "原任务已有人工重试记录，请打开该记录或重新选择研究能力")
    stamp = now or now_utc()
    session.add(
        ManualResearchRequest(
            request_id=request_id,
            actor_id=actor_id,
            pn_id=pn.id,
            capabilities=capabilities,
            budget_tokens=budget_tokens,
            max_searches=max_searches,
            body_hash=digest,
            status="queued",
            created_at=stamp,
        )
    )
    session.flush()
    job = AgentJob(
        kind="research",
        pn_id=pn.id,
        manual_request_id=request_id,
        created_at=stamp,
        available_at=stamp,
        priority=priority,
        retry_of_id=retry_of_id,
    )
    session.add(job)
    session.flush()
    session.add(
        AuditLog(
            actor_id=actor_id,
            action="research_request",
            entity="pn",
            entity_id=pn.id,
            detail={
                **body,
                "request_id": str(request_id),
                "job_id": str(job.id),
                "body_hash": digest,
            },
        )
    )
    return job, True


def cancel_job(session, job, request, message):
    """调用方先锁 job 再锁 request；撤销不依赖旧 worker 的租约。"""
    from app.models import AgentRun

    if request is not None and request.status in {"queued", "running"}:
        request.status = "cancelled"
    if job.status not in {"queued", "running"}:
        return
    job.status = "cancelled" if job.manual_request_id else "paused"
    job.error, job.finished_at = message, now_utc()
    job.lease_token, job.locked_until = None, None
    for run in session.scalars(
        select(AgentRun).where(
            AgentRun.job_id == job.id, AgentRun.status.in_(["running", "waiting_cloud"])
        )
    ):
        run.status, run.error, run.finished_at = "expired", message, job.finished_at


def cancel_actor_requests(session, actor_id):
    """停用账号事务持有人锁；不反向拿 PN 锁，避免与点击/领取锁序成环。"""
    jobs = session.scalars(
        select(AgentJob)
        .join(ManualResearchRequest, ManualResearchRequest.request_id == AgentJob.manual_request_id)
        .where(
            ManualResearchRequest.actor_id == actor_id,
            ManualResearchRequest.status.in_(["queued", "running"]),
        )
        .order_by(AgentJob.id)
        .with_for_update(of=AgentJob)
    ).all()
    for job in jobs:
        request = session.scalar(
            select(ManualResearchRequest)
            .where(ManualResearchRequest.request_id == job.manual_request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        cancel_job(session, job, request, "发起账号已停用，人工研究请求已取消")


def can_process_request(session):
    """跳过尚待绑定的原商城请求。停用账号仍走原有取消逻辑。"""
    if not session.info.get("unified_mode"):
        return True
    return ~(
        select(ManualResearchRequest.request_id)
        .join(User, User.id == ManualResearchRequest.actor_id)
        .where(
            ManualResearchRequest.request_id == AgentJob.manual_request_id,
            User.active.is_(True),
            ~active_person(session),
        )
        .exists()
    )


def request_for_job(session, job, *, claim=None):
    if job.manual_request_id is None or (
        claim and claim.manual_request_id != job.manual_request_id
    ):
        return None
    request = session.scalar(
        select(ManualResearchRequest)
        .where(
            ManualResearchRequest.request_id == job.manual_request_id,
            ManualResearchRequest.pn_id == job.pn_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        request is None
        or request.status not in {"queued", "running"}
        or not session.scalar(select(User.active).where(User.id == request.actor_id))
    ):
        cancel_job(session, job, request, "人工研究授权已失效，请人工点击发起新请求")
        return None
    if session.info.get("unified_mode") and not eligible(session, request.actor_id):
        # 已持有旧租约也不可继续联网，保留原请求，等实名绑定后再领取。
        return None
    return request


def finalize_revoked(session, claim):
    """只终结授权确已撤销的原请求；租约变化不能撤销仍有效的新领取。"""
    from app.catalog_task_models import CatalogQueueState

    session.scalar(select(PN).where(PN.id == claim.pn_id).with_for_update())
    job = session.scalar(
        select(AgentJob)
        .where(AgentJob.id == claim.id, AgentJob.kind == "research", AgentJob.pn_id == claim.pn_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None or job.manual_request_id != claim.manual_request_id:
        return False
    request = request_for_job(session, job, claim=claim)
    if request is None:
        if session.info.get("unified_mode") and job.status in {"queued", "running"}:
            return False
        cancel_job(session, job, None, "人工研究授权已失效，请人工点击发起新请求")
        return True
    if session.scalar(select(CatalogQueueState.research_paused).where(CatalogQueueState.id == 1)):
        cancel_job(session, job, request, "研究已紧急暂停，本次人工请求已取消；已有结果保留")
        return True
    return False


class ManualExecution:
    def __init__(self, sessions, claim):
        self.sessions, self.claim = sessions, claim

    def check(self, capability=None, *, reserve_tokens=0, searches=0, external=False):
        from app.agents.jobs import owned_research
        from app.catalog_task_models import CatalogQueueState

        with self.sessions.begin() as session:
            if session.scalar(
                select(CatalogQueueState.research_paused).where(CatalogQueueState.id == 1)
            ):
                raise ResearchStopped("研究已紧急暂停，已停止后续联网")
            owned = owned_research(session, self.claim)
            if owned is None:
                raise ResearchStopped("人工研究授权或任务租约已失效，已停止后续联网")
            request = request_for_job(session, owned[1], claim=self.claim)
            if capability and capability not in request.capabilities:
                raise ResearchError("本次点击未授权这项研究能力")
            if (
                request.reserved_tokens + request.settled_tokens + reserve_tokens
                > request.budget_tokens
            ):
                raise ResearchBudgetExceeded("人工请求 token 预算不足，已停止后续调用")
            if request.searches + searches > request.max_searches or (
                external and request.external_calls >= 100
            ):
                raise ResearchBudgetExceeded("人工请求联网次数已达上限")
            request.reserved_tokens += reserve_tokens
            request.searches += searches
            request.external_calls += int(external)
            return list(request.capabilities)

    def settle(self, reserved, tokens):
        # 只有收妥用量才释放预留；异常/未知计量继续占额，不能当作免费重试。
        with self.sessions.begin() as session:
            request = session.scalar(
                select(ManualResearchRequest)
                .where(ManualResearchRequest.request_id == self.claim.manual_request_id)
                .with_for_update()
            )
            request.reserved_tokens -= reserved
            request.settled_tokens += max(0, tokens)


@contextmanager
def execution_context(execution):
    token = _execution.set(execution)
    try:
        yield
    finally:
        _execution.reset(token)


def current_execution():
    return _execution.get()


def check_outbound(capability=None, **kwargs):
    execution = current_execution()
    if execution is not None:
        return execution.check(capability, **kwargs)
    return None
