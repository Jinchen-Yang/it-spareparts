"""模板适配器的规范行协议与不含 SN 的库存响应。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.schema_base import StrictInput
from app.services.pn import normalize_pn
from app.services.price_reference import ReferencePrice, SalesAverageCalculation

MAX_IMPORT_ROWS = 5000
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_QUANTITY = 2_000_000_000
Grade = Literal["good", "bad"]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class PriceReferenceResponse(BaseModel):
    """商城按当前用户过滤后的结果；权限字段不属于上游解析契约。"""

    model_config = ConfigDict(extra="forbid")
    pn: str
    prices: list[ReferencePrice] = Field(max_length=100)
    reference_only: Literal[True] = True
    purchase_restricted: bool = Field(description="当前用户无权查看采购价，与记录是否存在无关")
    calculation: SalesAverageCalculation | None = Field(
        default=None, description="销售均价口径；旧上游未提供时为空，不参与采购价权限判断"
    )


class NormalizedImportRow(StrictInput):
    """仅供受信任模板适配器调用，不接受浏览器传入规范行绕过文件校验。"""

    row_number: int = Field(ge=1, le=1_000_000, strict=True)
    pn: str = Field(min_length=1, max_length=256)
    grade: Grade = "bad"
    sn: str | None = Field(default=None, max_length=256)
    description: str = Field(default="", max_length=20000)
    occurred_at: datetime | None = None
    source_company: str = Field(default="", max_length=256)
    source_location: str = Field(default="", max_length=256)
    source_batch: str = Field(default="", max_length=256)
    source_category: str = Field(default="", max_length=256)
    physical_pn: str = Field(default="", max_length=256)
    ordered_pn: str = Field(default="", max_length=256)
    received_pn: str = Field(default="", max_length=256)
    source_sheet: str = Field(default="备件明细", max_length=100)

    @field_validator("pn")
    @classmethod
    def normalized_pn(cls, value: str) -> str:
        value = normalize_pn(value)
        if not value or len(value) > 256:
            raise ValueError("PN 归一后不能为空或超过 256 个字符")
        return value

    @field_validator("sn")
    @classmethod
    def optional_sn(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None

    @field_validator("occurred_at")
    @classmethod
    def aware_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("来源时间须由模板适配器明确时区")
        return value


class ImportSummary(BaseModel):
    pn: str
    grade: Grade
    quantity: int
    description: str = ""
    ordered_pns: list[str] = Field(default_factory=list)
    missing_received_count: int = 0
    conflicts: list[str] = Field(default_factory=list)


class SkippedImportRow(StrictInput):
    """只记录定位与固定原因，不把 SN 或来源单元格带到前台。"""

    row_number: int = Field(ge=1, le=1_000_000, strict=True)
    reason_code: Literal["missing_pn", "missing_grade", "missing_pn_and_grade"]


class ImportParseResult(StrictInput):
    rows: list[NormalizedImportRow] = Field(max_length=MAX_IMPORT_ROWS)
    skipped_rows: list[SkippedImportRow] = Field(default_factory=list, max_length=MAX_IMPORT_ROWS)


class SkippedImportPage(BaseModel):
    items: list[SkippedImportRow]
    total: int
    page: int
    page_size: int


class ImportBatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    file_name: str
    file_sha256: str
    adapter_version: str
    rows: int
    skipped_count: int
    total_rows: int
    summary: list[ImportSummary]
    original_summary: list[ImportSummary] | None = None
    receipt_backfilled_at: datetime | None = None
    status: Literal["previewed", "applied", "reverted"]
    created_at: datetime
    applied_at: datetime | None
    reverted_at: datetime | None


class ImportPage(BaseModel):
    items: list[ImportBatchResponse]
    total: int
    page: int
    page_size: int


class ImportConfiguration(BaseModel):
    configured: bool
    adapter_version: str | None
    message: str
    max_file_bytes: int = MAX_FILE_BYTES
    max_rows: int = MAX_IMPORT_ROWS


class StockAdjust(StrictInput):
    quantity: int = Field(ge=0, le=MAX_QUANTITY, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    reason: Reason


class RevertInput(StrictInput):
    reason: Reason


class StockLedgerItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    sku_id: UUID
    kind: Literal["in", "adjust", "revert", "opening", "merge", "reassign_out", "reassign_in"]
    qty: int
    balance_after: int
    reason: str
    batch_id: UUID | None
    operator_id: UUID
    created_at: datetime


class StockLedgerPage(BaseModel):
    items: list[StockLedgerItem]
    total: int
    page: int
    page_size: int


class ArchiveResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    file_sha256: str
    file_name: str
    sheets: list[dict]
    status: str
    error: str
    batch_id: UUID | None
    created_at: datetime


class ArchivePage(BaseModel):
    items: list[ArchiveResponse]
    total: int
    page: int
    page_size: int


class ArchiveRowResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    sheet_name: str
    row_number: int
    cells: list[dict]


class ArchiveRowPage(BaseModel):
    archive: ArchiveResponse
    items: list[ArchiveRowResponse]
    total: int
    page: int
    page_size: int
