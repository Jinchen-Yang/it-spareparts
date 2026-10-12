"""Excel 协作表只允许原行/列的标量覆盖，不接受表名、SQL 或公式执行。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.inventory_schemas import Reason
from app.schema_base import StrictInput


class CellChange(StrictInput):
    row_id: UUID
    column: int = Field(ge=1, le=64, strict=True)
    value: str | int | float | bool | None

    @field_validator("value", mode="before")
    @classmethod
    def scalar_value(cls, value):
        import math

        if value is not None and type(value) not in (str, int, float, bool):
            raise ValueError("单元格只能填写文本、数字、布尔值或空值")
        if isinstance(value, str) and len(value) > 20000:
            raise ValueError("单元格文本不能超过 20000 字符")
        if isinstance(value, str) and (
            "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
        ):
            raise ValueError("单元格不能包含无效字符")
        if type(value) in (int, float) and (abs(value) > 1e100 or not math.isfinite(value)):
            raise ValueError("数字超出范围")
        return value


class EditPreviewInput(StrictInput):
    expected_revision: int = Field(ge=0, strict=True)
    reason: Reason
    changes: list[CellChange] = Field(min_length=1, max_length=500)


class WorkbookView(BaseModel):
    id: UUID
    file_name: str
    sheets: list[dict]
    revision: int
    batch_id: UUID | None
    batch_status: str | None
    status: str
    created_at: datetime


class WorkbookPage(BaseModel):
    items: list[WorkbookView]
    total: int
    page: int
    page_size: int


class ColumnView(BaseModel):
    column: int
    letter: str
    label: str
    original_label: str


class CellView(BaseModel):
    column: int
    coordinate: str
    value: Any
    original_value: Any
    overridden: bool
    data_type: str
    number_format: str
    formula: str | None = None
    cached_value: Any = None


class MatchedProduct(BaseModel):
    id: UUID
    pn_norm: str
    pn_display: str
    thumbnail_url: str | None = None
    image_url: str | None = None


class CollaborationRow(BaseModel):
    id: UUID
    sheet_name: str
    row_number: int
    cells: list[CellView]
    inventory_status: Literal["inventory", "pending", "reverted", "skipped", "non_inventory"]
    message: str
    matched_pn: MatchedProduct | None = None


class CollaborationRowPage(BaseModel):
    workbook: WorkbookView
    columns: list[ColumnView]
    items: list[CollaborationRow]
    total: int
    page: int
    page_size: int


class CellDifference(BaseModel):
    row_id: UUID
    sheet_name: str
    row_number: int
    column: int
    coordinate: str
    before: Any
    after: Any


class StockDifference(BaseModel):
    pn: str
    grade: Literal["good", "bad"]
    quantity_before: int
    delta: int
    quantity_after: int


class EditPreviewResponse(BaseModel):
    preview_id: UUID
    archive_id: UUID
    expected_revision: int
    status: Literal["previewed", "applied"]
    applied_revision: int | None
    expires_at: datetime
    reason: str
    changes: list[CellDifference]
    stock_changes: list[StockDifference]
    notices: list[str]


class EditHistoryItem(EditPreviewResponse):
    actor_id: UUID
    created_at: datetime
    applied_at: datetime | None


class EditHistoryPage(BaseModel):
    items: list[EditHistoryItem]
    total: int
    page: int
    page_size: int
