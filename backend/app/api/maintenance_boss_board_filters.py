"""维保看板的查询与导出参数，合同号过滤也供明细工作台和总表使用。"""

from datetime import date

from fastapi import Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.date_validation import validate_date_order
from app.services import maintenance_boss_board as board
from app.services import maintenance_project_export as project_export
from app.services.maintenance_expense_integrity import normalize_contract_no


def _validate_board_window(
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
) -> tuple[date, date]:
    # 单边输入仍沿用服务层的当年年初 / 今天默认值。
    start, end = board.resolve_window(date_from, date_to)
    validate_date_order(start, end, from_name="from", to_name="to")
    return start, end


def _validate_summary_window(
    window: tuple[date, date] = Depends(_validate_board_window),
) -> None:
    try:
        board.previous_window(window)
    except OverflowError as exc:
        raise HTTPException(422, "日期范围过大或过早，无法计算环比期间") from exc


class ProjectSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str = Field(min_length=1, max_length=128)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=200)
    lifecycle: str = Field(default="all", pattern=r"^(ongoing|ended|missing|payment_complete|all)$")
    sort: str = Field(default="name", pattern=r"^(attention|orders|name|known_cost|cost_ratio)$")
    card_status: str | None = Field(default=None, pattern=r"^(normal|warning|alert)$")
    business_type: str = Field(
        default="all", pattern=board.BUSINESS_TYPE_FILTER_PATTERN)


class ProjectExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: list[str] = Field(min_length=1, max_length=len(project_export.EXPORT_FIELDS))
    q: str | None = Field(default=None, max_length=128)
    lifecycle: str = Field(default="all", pattern=r"^(ongoing|ended|missing|payment_complete|all)$")
    card_status: str | None = Field(default=None, pattern=r"^(normal|warning|alert)$")
    sort: str = Field(
        default="name",
        pattern=r"^(attention|orders|name|known_cost|cost_ratio)$",
    )
    # 所见即所得：导出必须吃与卡墙同一个筛选，否则「屏幕上 3 个、导出下来全量」。
    business_type: str = Field(
        default="all", pattern=board.BUSINESS_TYPE_FILTER_PATTERN)


def contract_no_filter(
    contract_no: str | None = Query(
        None, min_length=1, max_length=64,
        description="按挂靠销售订单号（XSDD）归一化相等过滤（#259）"),
) -> str | None:
    """合同筛选参数（#259）：去空白后为空的值一律 422。

    空串在两条路由上含义不同——SQL 侧只配「挂靠号本身是空白」的单，Python 侧连
    NULL 也配——与其各自猜，不如把它当成无效参数拒掉；想看全部就别传。
    """
    if contract_no is not None and not normalize_contract_no(contract_no):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "invalid_contract_no", "message": "合同号去空白后为空"},
        )
    return contract_no
