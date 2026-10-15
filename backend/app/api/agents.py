"""员工明确请求研究并追查来源；相同 request_id 只入队一次。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy import select

from app.agent_schemas import (
    AgentRunResponse,
    RefillResponse,
    ResearchHistoryResponse,
    ResearchJobResponse,
)
from app.agents.jobs import enqueue_research, retry_research
from app.auth import AuthDep, SessionDep
from app.models import PN, AgentJob, AgentRun, AiImageRecovery, ManualResearchRequest
from app.schema_base import StrictInput
from app.services.ai_image_recovery import public_recovery_status

router = APIRouter(tags=["智能补全"])


class ManualResearchInput(StrictInput):
    request_id: UUID
    capabilities: list[Literal["text", "images"]] = Field(min_length=1, max_length=2)
    budget_tokens: int | None = Field(default=None, description="兼容旧客户端，忽略此值")
    max_searches: int = Field(default=2, ge=1, le=2)


def public_job(database, job):
    if job is None:
        return None
    manual = (
        database.get(ManualResearchRequest, job.manual_request_id)
        if job.manual_request_id
        else None
    )
    return ResearchJobResponse.model_validate(job).model_copy(
        update={"capabilities": list(manual.capabilities) if manual else []}
    )


@router.post("/pn/{pn_id}/refill", response_model=RefillResponse, status_code=202)
def refill(
    pn_id: UUID, payload: ManualResearchInput, database: SessionDep, auth: AuthDep, request: Request
):
    pn = database.get(PN, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    job, created = enqueue_research(
        database,
        pn,
        actor_id=auth.user.id,
        settings=request.app.state.settings,
        **payload.model_dump(exclude={"budget_tokens"}),
    )
    database.commit()
    return {
        "job": public_job(database, job),
        "created": created,
        "message": "人工研究已排队" if created else "已返回同一次人工请求",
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
        "latest_job": public_job(database, job),
        "active_jobs": [
            public_job(database, active)
            for active in database.scalars(
                select(AgentJob)
                .where(
                    AgentJob.pn_id == pn_id,
                    AgentJob.kind == "research",
                    AgentJob.status.in_(["queued", "running"]),
                )
                .order_by(AgentJob.created_at, AgentJob.id)
            )
        ],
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


class RetryInput(ManualResearchInput):
    job_id: UUID


@router.post("/pn/{pn_id}/retry-research", response_model=RefillResponse, status_code=202)
def retry(pn_id: UUID, payload: RetryInput, database: SessionDep, auth: AuthDep, request: Request):
    pn = database.get(PN, pn_id)
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    job, created = retry_research(
        database,
        pn,
        payload.job_id,
        actor_id=auth.user.id,
        settings=request.app.state.settings,
        **payload.model_dump(exclude={"job_id", "budget_tokens"}),
    )
    database.commit()
    return {
        "job": public_job(database, job),
        "created": created,
        "message": "人工重试已排队" if created else "已返回同一次人工重试",
    }
