"""合并预览与可恢复任务的公开协议，复制对象键不对浏览器开放。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schema_base import StrictInput


class MergePair(StrictInput):
    source_pn_id: UUID
    target_pn_id: UUID

    @model_validator(mode="after")
    def different(self):
        if self.source_pn_id == self.target_pn_id:
            raise ValueError("源 PN 与主 PN 不能相同")
        return self


class MergeCreate(MergePair):
    version_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: UUID


class MergePreview(BaseModel):
    source: dict
    target: dict
    quantities: dict[str, int]
    images: list[dict]
    version_token: str


class MergeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    source_pn_id: UUID
    target_pn_id: UUID
    source_pn: str
    target_pn: str
    status: Literal["queued", "running", "failed", "applied", "cancelled"]
    copied: int
    total: int
    attempts: int
    error_code: str | None
    # 创建阶段已成功写穿 itsp merge；此类任务只能重试/继续，不能取消。
    itsp_written: bool = False
    created_at: datetime
    applied_at: datetime | None


class MergePage(BaseModel):
    items: list[MergeResponse]
    total: int
    page: int
    page_size: int
