"""员工可以触发补全并追查来源，同 PN 24 小时复用已有任务。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select

from app.agent_schemas import AgentRunResponse, RefillResponse, ResearchHistoryResponse
from app.agents.jobs import enqueue_research, retry_research
from app.auth import AuthDep, SessionDep
from app.models import PN, AgentJob, AgentRun, AiImageRecovery, AuditLog
from app.schema_base import StrictInput
from app.services.ai_image_recovery import public_recovery_status
from app.services.gallery import lock_pn

router = APIRouter(tags=["智能补全"])


@router.post("/pn/{pn_id}/refill", response_model=RefillResponse, status_code=202)
def refill(pn_id: UUID, database: SessionDep, auth: AuthDep):
    pn = lock_pn(database, pn_id)
    job, created = enqueue_research(database, pn)
    if created:
        database.add(
            AuditLog(
                actor_id=auth.user.id,
                action="research_enqueue",
                entity="pn",
                entity_id=pn.id,
                detail={"job_id": str(job.id)},
            )
        )
    database.commit()
    return {
        "job": job,
        "created": created,
        "message": "已排队补全" if created else "24 小时内已有补全任务，已返回该任务",
    }


@router.get("/pn/{pn_id}/runs", response_model=ResearchHistoryResponse)
def history(
    pn_id: UUID,
    database: SessionDep,
    auth: AuthDep,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    if database.get(PN, pn_id) is None:
        raise HTTPException(404, "PN 不存在")
    job = database.scalar(
        select(AgentJob)
        .where(AgentJob.pn_id == pn_id, AgentJob.kind == "research")
        .order_by(AgentJob.created_at.desc())
        .limit(1)
    )
    runs = database.scalars(
        select(AgentRun)
        .where(AgentRun.pn_id == pn_id)
        .order_by(AgentRun.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "latest_job": job,
        "runs": runs,
        "threshold": request.app.state.settings.ai_confidence_threshold,
        "image_recoveries": [
            public_recovery_status(row)
            for row in database.scalars(
                select(AiImageRecovery)
                .where(AiImageRecovery.pn_id == pn_id)
                .order_by(AiImageRecovery.updated_at.desc(), AiImageRecovery.image_id)
                .limit(100)
            )
        ],
    }


@router.get("/agent-runs/{run_id}", response_model=AgentRunResponse)
def get_run(run_id: UUID, database: SessionDep, auth: AuthDep):
    run = database.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(404, "补全记录不存在")
    return run


class RetryInput(StrictInput):
    job_id: UUID


@router.post("/pn/{pn_id}/retry-research", response_model=RefillResponse, status_code=202)
def retry(pn_id: UUID, payload: RetryInput, database: SessionDep, auth: AuthDep):
    pn = lock_pn(database, pn_id)
    job, created = retry_research(database, pn, payload.job_id)
    if created:
        database.add(
            AuditLog(
                actor_id=auth.user.id,
                action="research_retry",
                entity="pn",
                entity_id=pn.id,
                detail={"job_id": str(job.id), "previous_job_id": str(payload.job_id)},
            )
        )
    database.commit()
    return {
        "job": job,
        "created": created,
        "message": "已保留原记录并重新排队" if created else "已返回同一次重试任务",
    }
