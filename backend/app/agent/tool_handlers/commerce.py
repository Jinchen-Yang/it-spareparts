"""采购、利润和库存工具的查询范围与返回字段控制。"""

from datetime import date

from sqlalchemy.orm import Session

from app import security
from app.services import inventory, profit, purchase_analysis, purchase_query

_RECENT_LIMIT_MAX = 50
_RECENT_DAYS_MAX = 365
_RANK_ROWS = 50

LIST_RECENT_PURCHASES = {
    "type": "function",
    "function": {
        "name": "list_recent_purchases",
        "description": (
            "查最近的采购记录（跨型号时间线，按采购日期倒序）：日期/供应商/型号/数量/单价"
            "（含 is_tax_inclusive 标识该单价是含税还是不含税）。"
            "回答'最近买了什么''XX 最近进价多少笔'这类问题用它；"
            "查某一个型号的完整行情仍用 get_part_overview。"
            f"query 可按 型号/描述/品牌 关键词过滤；days 默认 30 天，最大 {_RECENT_DAYS_MAX}。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词过滤（型号/描述/品牌），可省略"},
                "days": {"type": "integer",
                         "description": f"最近多少天，默认 30，最大 {_RECENT_DAYS_MAX}"},
                "supplier": {"type": "string", "description": "供应商名过滤，可省略"},
                "limit": {"type": "integer",
                          "description": f"返回条数，默认 20，最大 {_RECENT_LIMIT_MAX}"},
            },
        },
    },
}

GET_PROFIT_RANKING = {
    "type": "function",
    "function": {
        "name": "get_profit_ranking",
        "description": (
            "利润聚合排名（维度三选一：part=按型号 / salesperson=按销售员 / customer=按客户），"
            f"含营收、两种成本法的毛利与毛利率。按营收降序，最多返回前{_RANK_ROWS}行。可选日期范围过滤。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "dimension": {"type": "string", "enum": ["part", "salesperson", "customer"]},
                "date_from": {"type": "string", "description": "起始日期 YYYY-MM-DD，可选"},
                "date_to": {"type": "string", "description": "截止日期 YYYY-MM-DD，可选"},
            },
            "required": ["dimension"],
        },
    },
}

GET_PURCHASE_ANALYSIS = {
    "type": "function",
    "function": {
        "name": "get_purchase_analysis",
        "description": (
            "采购分析聚合（早会/批量采购计划的核心数据）：窗口内逐型号统计——采购次数/总量/"
            "价格区间与最近价(含税、不含税分列，均为单据原值)/价格趋势(up|down|flat|new)/"
            "来源渠道拆分(淘宝/京东/个人/正规供应商)/系统初筛建议(批量补库=频发、谈价=价格在涨、"
            "偶发)。KPI 含采购总额(含税/不含税双口径)、单数、来源构成。rows 按采购次数降序。"
            "「哪些型号该批量采购」「最近采购花了多少」「XX 采购价走势」用它。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "统计窗口天数，默认 30，最大 365"},
                "q": {"type": "string", "description": "型号/描述关键词过滤，可省略"},
                "supplier": {"type": "string", "description": "供应商名过滤，可省略"},
                "top": {"type": "integer", "description": "返回型号行数，默认 20，最大 50"},
                "exclude_designated": {"type": "boolean",
                                       "description": "是否排除「指定采购」大额补库单，默认 true（聚焦应急采购）"},
            },
        },
    },
}

GET_INVENTORY = {
    "type": "function",
    "function": {
        "name": "get_inventory",
        "description": (
            "分页查询库存（锚定动态口径=最近盘点/快照做期初+之后单据流水实时推算，型号级）："
            "按 型号/描述/品牌 关键词过滤，返回 动态可用数量/期初(锚点日)/期初后入库/出库(销售+维保)/"
            "分仓参考(快照行,含单位成本与库存金额)。「XX 还有多少库存」用它；"
            "单个型号的完整行情（含通用号库存）用 get_part_overview。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "型号/描述/品牌关键词，可省略"},
                "limit": {"type": "integer", "description": "返回条数，默认 20，最大 50"},
            },
        },
    },
}

GET_CANCELLATION_STATS = {
    "type": "function",
    "function": {
        "name": "get_cancellation_stats",
        "description": (
            "采购取消/作废统计（按月/季/年）：各期间总单数、取消单数、取消率、取消金额。"
            "判断采购流程质量与供应异常（某月取消率突增=供应/审批出问题）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "granularity": {"type": "string", "enum": ["month", "quarter", "year"],
                                "description": "统计粒度，默认 month"},
                "days": {"type": "integer", "description": "只统计最近 N 天，可省略=全部"},
            },
        },
    },
}


def _parse_date(v) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def _purchase_access_error(ctx: security.UserContext, supplier: str | None = None) -> str | None:
    if not security.page_allowed(ctx, "page_purchases"):
        return "无权限：当前账号不能查看采购记录。"
    if purchase_query.supplier_filter_denied(ctx, supplier):
        return "无权限：当前账号不能按供应商筛选。"
    return None


def _list_recent_purchases(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if error := _purchase_access_error(ctx, args.get("supplier")):
        return {"error": error}
    limit = min(int(args.get("limit") or 20), _RECENT_LIMIT_MAX)
    days = min(int(args.get("days") or 30), _RECENT_DAYS_MAX)
    data = purchase_query.recent_purchases(
        db, ctx, q=args.get("query"), days=days,
        supplier=args.get("supplier"), page=1, page_size=limit)
    if data["total"] > limit:
        data["note"] = f"共 {data['total']} 条，仅返回最近 {limit} 条，可加 query 过滤"
    return security.apply_field_visibility(data, ctx)


def _get_profit_ranking(db: Session, args: dict, ctx: security.UserContext) -> dict:
    # 防恶性竞争：销售角色禁用按销售员/客户的排名（直接暴露同事经营数据）
    if security.is_scoped_sales(ctx):
        return {"error": "无权限：销售角色不能查看按客户/销售员的经营排名（防恶性竞争）。"
                          "可以问某个型号的行情价或你自己的成交。"}
    if not security.page_allowed(ctx, "page_profit"):
        return {"error": "无权限：当前账号不能查看利润分析。"}
    dim = args.get("dimension", "part")
    if dim not in ("part", "salesperson", "customer"):
        dim = "part"
    try:
        return profit.aggregate_for_user(
            db, dim, _parse_date(args.get("date_from")), _parse_date(args.get("date_to")),
            False, ctx, top=_RANK_ROWS,
        )
    except PermissionError:
        return {"error": "无权限：当前账号不能按客户或销售员查看利润排名。"}


def _get_purchase_analysis(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if error := _purchase_access_error(ctx, args.get("supplier")):
        return {"error": error}
    days = min(int(args.get("days") or 30), 365)
    top = min(int(args.get("top") or 20), 50)
    excl = args.get("exclude_designated")
    data = purchase_analysis.analysis(
        db, ctx, days=days, exclude_designated=True if excl is None else bool(excl),
        q=args.get("q"), supplier=args.get("supplier"), top=top)
    for r in data.get("rows", []):
        r.pop("daily", None)           # 逐日火花线数组对模型无用且费 token
    return security.apply_field_visibility(data, ctx)


def _get_inventory(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if not security.page_allowed(ctx, "page_inventory"):
        return {"error": "无权限：当前账号不能查询库存。"}
    limit = min(int(args.get("limit") or 20), 50)
    data = inventory.list_dynamic(db, args.get("query"), page=1, page_size=limit, user_ctx=ctx)
    if data.get("total", 0) > limit:
        data["note"] = f"共 {data['total']} 个型号，仅返回动态库存最高的前 {limit} 个；可加 query 过滤"
    return security.apply_field_visibility(data, ctx)


def _get_cancellation_stats(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if error := _purchase_access_error(ctx):
        return {"error": error}
    gran = args.get("granularity") or "month"
    days = args.get("days")
    data = purchase_analysis.cancellation_stats(
        db, ctx, granularity=gran, days=int(days) if days else None)
    return security.apply_field_visibility(data, ctx)
