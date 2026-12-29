"""型号只读查询。保留逐请求身份、字段净化及池内参考价的独立页面授权。"""

from datetime import date

from fastapi import Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_role
from app.db import get_db
from app.security import (
    UserContext,
    apply_field_visibility,
    get_current_user_context,
    record_access_log,
    require_page,
)
from app.services import part_overview, part_resolver, part_search, pool_price_analysis, price_reference
from app.services.maintenance_read_api import Access, read_api
from app.services.resale_price_reference import PriceReferenceUnavailable


def suggest(
    q: str = Query(""),
    limit: int = Query(10, ge=1, le=30),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> list[dict]:
    """实时联想只返回候选身份与匹配证据，沿用型号搜索的鉴权和字段净化。"""
    q_norm = q.strip()
    record_access_log(ctx, "suggest", "parts", {"q": q_norm or None, "limit": limit})
    if not q_norm:
        return []
    return apply_field_visibility(part_search.search(db, q_norm, limit=limit), ctx)


async def search(
    request: Request,
    response: Response,
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    part_type: str | None = Query(None, description="HDD | SSD | RAM"),
    interface: str | None = Query(None, description="SAS | SATA | NVME | FC | SCSI"),
    capacity_min: float | None = Query(None, description="容量下限(GB)"),
    capacity_max: float | None = Query(None, description="容量上限(GB)"),
    category_major: str | None = Query(None, description="一级品类名，如 硬盘/内存/卡/CPU"),
    category_minor: str | None = Query(None, description="二级品类名，如 显卡GPU/SAS-HDD-3.5"),
    defer_similar: bool = Query(False, description="唯一精确命中时先返回主项，客户端随后补取相似型号"),
    browse: bool = Query(False, description="全量浏览分页(主数据管理页)：文字查询也走 search_parts，"
                         "跨PN+描述分词模糊、真实 total、可翻到底；关=智能解析取Top(型号查询)"),
    db: Session = Depends(get_db),
    role: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    # whitespace-only q 视同空：避免滑进 structured 分支触发 '%   %' 全表 LIKE
    q_norm = (q or "").strip() or None
    has_spec_filter = any(
        x is not None for x in (part_type, interface, capacity_min, capacity_max,
                                category_major, category_minor))
    # browse=True：主数据管理需要"浏览所有匹配、可翻页看全"，走 search_parts(全量分页)；
    # 否则纯文本走 resolver(相似度取 Top 单页，型号查询"这是哪个料号"语义)。见宋总 2026-07-06 反馈。
    branch = "resolver" if (q_norm and not has_spec_filter and not browse) else "structured"
    # 审计带 branch：纯文本走近似解析(可能含 merged 墓碑标签)，结构化走 part_id 浏览
    # (排除墓碑)——同一 URL 两种语义，事后溯源必须能区分
    filters = {"q": q_norm, "branch": branch}
    if defer_similar and branch == "resolver":
        filters["defer_similar"] = True
    access = Access("search", "parts", filters)
    if branch == "resolver":
        params = dict(q=q_norm, page=page, page_size=page_size, defer_similar=defer_similar)

        def resolve(tx: Session) -> dict:
            # 纯文本查询：近似解析（pg_trgm 召回 + 精排），结果单页带 part_id/score/match_reason。
            # exact=True（统一搜索：查询与 PN/别名完全一致）→ items 只有唯一标准型号，前端据此
            # 直开型号全景；相似候选降级到 similar_items 独立区域，不与精确结果混排。
            data = part_resolver.resolve(tx, q_norm, log_miss=False, limit=page_size, operated_by=role,
                                         include_similar=not defer_similar)
            data = {"total": len(data["items"]), "page": 1, "page_size": page_size,
                    "exact": data["exact"], "items": data["items"],
                    "similar_items": data["similar_items"],
                    "low_confidence": data["low_confidence"], "ambiguous": data["ambiguous"]}
            if defer_similar and data["exact"]:
                data["similar_deferred"] = True
            return apply_field_visibility(data, ctx)

        return await read_api(request, db, ctx, access, params, resolve, fast=defer_similar)

    def structured(tx: Session) -> dict:
        # 空查询浏览，或带结构化规格过滤：走 part_id 主口径的 search_parts（含 merged 墓碑排除）
        data = part_overview.search_parts(tx, q_norm, page, page_size, ctx,
                                          part_type=part_type, interface=interface,
                                          capacity_min=capacity_min, capacity_max=capacity_max,
                                          category_major=category_major, category_minor=category_minor)
        return apply_field_visibility(data, ctx)

    return await read_api(request, db, ctx, access, {}, structured)


def part_categories(db: Session = Depends(get_db), _: str = Depends(current_role)) -> dict:
    """型号查询「按品类筛选」的下拉数据：实际存在于型号上的（一级品类 → 二级品类列表）。
    任意登录用户可用（搜索页对所有角色开放，与 master/categories 的编辑权门分开）。"""
    from app.models.dimensions import DimPart as _DP
    rows = db.execute(
        select(_DP.category_major, _DP.category_minor)
        .where(_DP.status == "active", _DP.category_major.is_not(None)).distinct()
    ).all()
    tree: dict[str, list[str]] = {}
    for ma, mi in rows:
        tree.setdefault(ma, [])
        if mi and mi not in tree[ma]:
            tree[ma].append(mi)
    return {"categories": [{"major": ma, "minors": sorted(mis)}
                           for ma, mis in sorted(tree.items())]}


def overview(
    pn_std: str | None = Query(None, min_length=1),
    part_id: int | None = Query(None, ge=1, description="稳定深链主键（/parts?part_id=）；与 pn_std 二选一，同传时以 part_id 为准"),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    if pn_std is None and part_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "pn_std 与 part_id 至少传一个")
    record_access_log(ctx, "overview", "part", {"pn_std": pn_std, "part_id": part_id})
    data = part_overview.get_overview(db, pn_std, ctx, part_id=part_id)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            f"型号不存在: {pn_std if part_id is None else f'part_id={part_id}'}")
    return apply_field_visibility(data, ctx)


class PriceRefsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_ids: list[int] = Field(min_length=1, max_length=200)
    window_days: int = Field(30, ge=1, le=366)


def price_refs(
    body: PriceRefsRequest,
    response: Response,
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """批量参考价：销售均价全员可见，采购均价按 data_purchase_cost 字段组收敛。"""
    unique_ids = list(dict.fromkeys(body.part_ids))
    try:
        items = price_reference.batch(
            db, unique_ids, ctx, window_days=body.window_days
        )
    except PriceReferenceUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "参考价暂不可用，请稍后重试",
        ) from exc
    record_access_log(ctx, "price_refs", "part", {"count": len(unique_ids)})
    response.headers["Cache-Control"] = "no-store"
    return {"items": {str(part_id): item for part_id, item in items.items()}}


def purchases(
    pn_std: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return apply_field_visibility(part_overview.list_purchases(db, pn_std, page, page_size, ctx), ctx)


def sales(
    pn_std: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    return apply_field_visibility(part_overview.list_sales(db, pn_std, page, page_size, ctx), ctx)


class PoolReferencesRequest(BaseModel):
    part_ids: list[int] = Field(min_length=1, max_length=50)
    range: str | None = Field("90d", pattern="^(30d|90d|365d|all|custom)$")
    date_from: date | None = None
    date_to: date | None = None
    purchase_type: str | None = None


def pool_reference(
    part_id: int,
    range_: str | None = Query("90d", alias="range", pattern="^(30d|90d|365d|all|custom)$"),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    purchase_type: str | None = Query(None, description="仅查看指定采购类型"),
    db: Session = Depends(get_db),
    _role: str = Depends(current_role),
    _page: None = Depends(require_page("page_pool_analysis")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        data = pool_price_analysis.reference(
            db, part_id, range_=range_, date_from=date_from, date_to=date_to,
            purchase_type=purchase_type)
    except pool_price_analysis.WindowValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "型号不存在")
    record_access_log(ctx, "pool_reference", "part", {
        "part_id": part_id, "purchase_type": purchase_type})
    # 池内历史价属于价格纪律事实，不是利润成本；专用净化器只按池治理、供应商、
    # 客户权限处理，不能再套全局 data_purchase_cost 脱敏。
    return pool_price_analysis.apply_visibility(data, ctx)


def pool_references(
    body: PoolReferencesRequest,
    db: Session = Depends(get_db),
    _role: str = Depends(current_role),
    _page: None = Depends(require_page("page_pool_analysis")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    try:
        items = pool_price_analysis.references(
            db, body.part_ids, range_=body.range,
            date_from=body.date_from, date_to=body.date_to,
            purchase_type=body.purchase_type)
    except pool_price_analysis.WindowValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    record_access_log(ctx, "pool_references", "part", {
        "count": len(body.part_ids), "purchase_type": body.purchase_type})
    return {"items": pool_price_analysis.apply_visibility(items, ctx)}
