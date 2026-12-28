"""模型只输出候选资料，外部文字不能直接触发数据库或文件操作。"""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=500)
    url: HttpUrl
    snippet: str = Field(default="", max_length=10000)
    image_urls: list[HttpUrl] = Field(default_factory=list, max_length=20)


class RejectedEvidence(BaseModel):
    title: str = Field(max_length=500)
    url: HttpUrl
    reason: Literal[
        "homepage_or_listing",
        "pn_not_matched",
        "short_pn_context_missing",
        "compatibility_reference",
    ]


class SearchResult(BaseModel):
    evidence: list[Evidence] = Field(default_factory=list, max_length=30)
    rejected_evidence: list[RejectedEvidence] = Field(default_factory=list, max_length=30)
    provider: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=200)
    tokens: int = Field(default=0, ge=0)


FieldName = Literal[
    "brand",
    "manufacturer",
    "category_major",
    "category_minor",
    "summary",
    "specs",
    "good_title",
    "good_description",
    "bad_title",
    "bad_description",
]


class FieldProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: FieldName
    value: str | dict[str, str | int | float | bool]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    source_urls: list[HttpUrl] = Field(default_factory=list, max_length=10)

    @field_validator("value")
    @classmethod
    def bound_value(cls, value):
        import json

        if len(json.dumps(value, ensure_ascii=False, allow_nan=False)) > 20000:
            raise ValueError("补全内容过长")
        if isinstance(value, dict) and len(value) > 100:
            raise ValueError("参数项过多")
        return value


class ImageProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: HttpUrl
    source_url: HttpUrl
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    has_foreign_watermark: bool = False


class ImageValidationIssue(BaseModel):
    """适配器生成的诊断，只保留索引和校验类型，不记录原始值或网址。"""

    model_config = ConfigDict(extra="forbid")
    index: int | None = Field(default=None, ge=0, lt=20)
    reason: Literal["invalid_collection", "invalid_candidate"]
    error_types: list[str] = Field(default_factory=list, max_length=8)


class AnalysisResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[FieldProposal] = Field(default_factory=list, max_length=10)
    images: list[ImageProposal] = Field(default_factory=list, max_length=20)
    image_validation_errors: list[ImageValidationIssue] = Field(default_factory=list, max_length=20)
    provider: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=200)
    tokens: int = Field(default=0, ge=0)

    @field_validator("fields")
    @classmethod
    def unique_and_typed(cls, fields):
        if len({item.field for item in fields}) != len(fields):
            raise ValueError("同一字段不能重复补全")
        for item in fields:
            if (item.field == "specs") != isinstance(item.value, dict):
                raise ValueError("参数必须是对象，其他补全字段必须是文字")
            limit = (
                100
                if item.field in {"brand", "manufacturer", "category_major", "category_minor"}
                else 200
            )
            if (item.field.endswith("title") or limit == 100) and len(item.value) > limit:
                raise ValueError("补全字段超过商品字段长度")
        return fields


class ResearchAdapter(Protocol):
    async def search(self, pn: str) -> SearchResult: ...
    async def analyze(self, pn: str, evidence: list[Evidence]) -> AnalysisResult: ...


class ResearchError(Exception):
    """异常消息不带模型密钥、请求体或原始签名 URL。"""


class ResearchBudgetExceeded(ResearchError):
    """本次人工请求额度已耗尽，不能靠重试增加额度。"""


class ResearchStopped(ResearchError):
    """撤权、紧急停止或租约失效，禁止继续后续阶段。"""


def safe_record(value: Any) -> Any:
    """模型结构由 Pydantic 限长后才进入运行记录。"""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value
