"""备件解析、型号全景及批量查价。"""

from sqlalchemy.orm import Session

from app import security
from app.services import part_overview, part_resolver

_SEARCH_LIMIT_MAX = 20
_BULK_MAX = 60

SEARCH_PARTS = {
    "type": "function",
    "function": {
        "name": "search_parts",
        "description": (
            "搜索备件，返回按匹配度排序的候选。四种查询方式都支持：①型号 PN（容错连字符/"
            "大小写/后缀差异/历史别名，如 4089RT vs 4089-RT）；②整段标准描述（如 '8TB 6Gb/s "
            "7.2K 256MB Cache 3.5-inch SATA HDD'——找同描述的所有型号）；③规格词组合（如 "
            "'8TB 7.2K SATA' 或 'Seagate 8TB'，词序无关、全部命中即返回；写法差异自动互通："
            "6Gbps=6Gb/s、3.5寸=3.5inch=3.5-inch、7200rpm=7.2K、8T=8TB）；④品牌/描述关键词。"
            "每条带 score(0~1)与 match_reason。low_confidence=true 表示没有可靠匹配，"
            "此时应把候选列给用户确认，不要擅自选择；同规格多品牌会轮播展示，指定品牌请把"
            "品牌词加进查询。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "用户原话中的型号或描述，如 'super 4089RT-x 准系统'"},
                "limit": {"type": "integer",
                          "description": f"返回条数，默认 10，最大 {_SEARCH_LIMIT_MAX}"},
            },
            "required": ["query"],
        },
    },
}

GET_PART_OVERVIEW = {
    "type": "function",
    "function": {
        "name": "get_part_overview",
        "description": (
            "获取某型号的完整全景：基本信息(描述/品牌/品类)、近20单采购(供应商/单价，含税口径"
            "跟随订单标识)、近20单销售(客户/单价)、分仓库存、**替代料（通用号自动成组：查任一"
            "号能看到组内全部互替号，每个号带当前库存合计——缺货时用它找可替代供货）**、"
            "两种成本法(移动加权/FIFO)平均成本与毛利率、历史询价区间、近90天销售速率。"
            "报价、采购压价、解释型号、找替代都以此为依据。pn_std 必须是 search_parts 返回的准确值。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"pn_std": {"type": "string", "description": "标准型号，精确值"}},
            "required": ["pn_std"],
        },
    },
}

LOOKUP_PRICES_BULK = {
    "type": "function",
    "function": {
        "name": "lookup_prices_bulk",
        "description": (
            "批量查价（询价单场景核心工具）：对每个型号文本做近似解析并返回 最近采购价/日期、"
            "近期加权成交参考价(ref_sale_price)、近90天均售价、库存合计。每项带 status：ok=唯一命中已附价格；ambiguous=多规格变体"
            "（带候选列表，需逐项给用户确认或在结果中标注）；not_found=没找到。"
            f"一次最多 {_BULK_MAX} 个，超过请分批。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {"type": "array", "items": {"type": "string"},
                            "description": "型号文本数组（可以是客户原话写法）"},
            },
            "required": ["queries"],
        },
    },
}


def _search_parts(db: Session, args: dict, ctx: security.UserContext) -> dict:
    q = str(args.get("query", "")).strip()
    if not q:
        return {"error": "query 不能为空"}
    limit = min(int(args.get("limit") or 10), _SEARCH_LIMIT_MAX)
    return part_resolver.resolve(db, q, limit=limit, operated_by=ctx.role)


def _get_part_overview(db: Session, args: dict, ctx: security.UserContext) -> dict:
    pn = str(args.get("pn_std", "")).strip()
    data = part_overview.get_overview(db, pn, ctx)
    if data is None:
        return {"error": f"型号不存在: {pn}。请先用 search_parts 找到准确 pn_std。"}
    return security.apply_field_visibility(data, ctx)


def _lookup_prices_bulk(db: Session, args: dict, ctx: security.UserContext) -> dict:
    queries = args.get("queries")
    if not isinstance(queries, list) or not queries:
        return {"error": "queries 需为非空字符串数组"}
    if len(queries) > _BULK_MAX:
        return {"error": f"一次最多 {_BULK_MAX} 个（收到 {len(queries)}），请分批调用"}
    results, counts = [], {"ok": 0, "ambiguous": 0, "not_found": 0}
    for raw in queries:
        q = str(raw).strip()
        if not q:
            continue
        r = part_resolver.resolve(db, q, limit=3, operated_by=ctx.role)
        cands = [{"pn_std": i["pn_std"], "description": i["description"], "score": i["score"]}
                 for i in r["items"][:3]]
        if not r["items"] or r["low_confidence"]:
            counts["not_found"] += 1
            results.append({"query": q, "status": "not_found", "candidates": cands})
        elif r["ambiguous"]:
            counts["ambiguous"] += 1
            results.append({"query": q, "status": "ambiguous", "candidates": cands})
        else:
            top = r["items"][0]
            counts["ok"] += 1
            results.append({"query": q, "status": "ok", "pn_std": top["pn_std"],
                            "description": top["description"], "score": top["score"],
                            **part_overview.quick_pricing(db, top["pn_std"])})
    # 按角色脱敏：sales 看不到采购成本（quick_pricing 的 last/recent_purchase_* 进 purchase_cost 组），
    # 但保留售价聚合（avg_sale_price_90d/ref_sale_price）。与其它工具出口一致。
    return security.apply_field_visibility({"results": results, "summary": counts}, ctx)
