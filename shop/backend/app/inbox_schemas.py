"""共享收件箱只接收已有本人票据；客户端不提供存储key、hash或后台任务状态。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.recognize_schemas import RecognizedCandidate
from app.schema_base import StrictInput


class InboxReceive(StrictInput):
    upload_id: UUID
    group_id: UUID | None = None
    client_order: int = Field(default=0, ge=0, le=2147483647, strict=True)
    source: Literal["phone", "upload"] = "upload"
    target_pn_id: UUID | None = None
    recognize: bool = False
    is_defect: bool = False


class InboxRevision(StrictInput):
    expected_revision: int = Field(ge=0, strict=True)


class InboxClaim(InboxRevision):
    take_over: bool = False


class InboxConfirm(InboxRevision):
    idempotency_key: UUID
    pn_id: UUID | None = None
    new_pn: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
        | None
    ) = None
    is_defect: bool = False

    @field_validator("new_pn")
    @classmethod
    def valid_pn(cls, value):
        if value is not None:
            from app.services.pn import normalize_pn

            if not 0 < len(normalize_pn(value)) <= 256 or any(ord(char) < 32 for char in value):
                raise ValueError("PN必须为1至256字符且不含控制字符")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("PN包含无效字符") from None
        return value

    @model_validator(mode="after")
    def one_target(self):
        if (self.pn_id is None) == (self.new_pn is None):
            raise ValueError("请选择已有PN或明确创建新PN，两者只能填写一项")
        return self


class InboxPerson(BaseModel):
    id: UUID
    username: str


class InboxItem(BaseModel):
    id: UUID
    upload_id: UUID
    group_id: UUID
    client_order: int
    source: Literal["phone", "upload"]
    filename: str
    status: Literal["receiving", "ready", "assigning", "assigned", "failed", "deleted"]
    revision: int
    processing_stage: Literal["receive", "thumbnail", "recognize", "archive"] | None
    task_status: Literal["queued", "running", "waiting_cloud", "failed", "done"] | None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    uploaded_by: InboxPerson
    claimed_by: InboxPerson | None = None
    claim_expires_at: datetime | None = None
    classified_by: InboxPerson | None = None
    pn_id: UUID | None = None
    image_id: UUID | None = None
    url: str | None = None
    thumb_url: str | None = None
    width: int | None = None
    height: int | None = None
    bytes: int
    candidates: list[RecognizedCandidate]
    # 识别物品的规范大类与置信度；旧数据或模型未给出时为 None。
    recognition_item_category: str | None = None
    recognition_category_confidence: float | None = None
    recognition_requested: bool
    recognition_status: Literal["pending", "done", "failed"]
    recognition_error: str | None = None


class InboxPage(BaseModel):
    items: list[InboxItem]
    total: int
    page: int
    page_size: int
