"""AI 运行记录仅包含结构化资料，不暴露模型凭据或签名图片 URL。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ResearchJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    pn_id: UUID
    status: Literal["queued", "running", "done", "failed", "cancelled", "paused"]
    manual_request_id: UUID | None
    capabilities: list[Literal["text", "images"]] = Field(default_factory=list)
    attempts: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RefillResponse(BaseModel):
    job: ResearchJobResponse
    created: bool
    message: str


class AgentRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    job_id: UUID
    pn_id: UUID
    attempt: int
    status: Literal["running", "done", "failed", "expired", "waiting_cloud"]
    threshold: float
    pn_revision: int
    steps: list[dict]
    result: dict
    models: dict
    cost_tokens: int
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class ImageRecoveryResponse(BaseModel):
    image_id: UUID
    status: Literal["pending", "running", "done", "failed", "skipped"]
    attempts: int
    error_code: str | None
    message: str
    updated_at: datetime


class ResearchHistoryResponse(BaseModel):
    latest_job: ResearchJobResponse | None
    active_jobs: list[ResearchJobResponse] = Field(default_factory=list)
    runs: list[AgentRunResponse]
    threshold: float
    image_recoveries: list[ImageRecoveryResponse] = Field(default_factory=list)
