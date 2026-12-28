"""采购记录 API（合同重点：销售和采购都能直接看最近采购）。

页面级准入 require_page("page_purchases")：销售/采购/老板/只读/管理员均 page_purchases=True
可达（甲方 2026-06-15 确认销售也要能查采购记录）。字段级仍过 apply_field_visibility：
未授权角色的供应商等仍被遮（销售 data_supplier=False → 供应商列为空，但进价可见）。

采购分析（D-39，客户需求 Round1）挂在独立页面键 page_purchase_analytics（模板仅 boss，
admin 由 page_permission_allowed 恒放行），与上面的采购记录页共用本路由前缀。
"""
import csv
import io
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.services.sales_export_text import ExportTextTooLong, safe_formula_text

from app.api.query_bounds import ANALYTICS_PAGE_MAX, ANALYTICS_PAGE_SIZE_MAX, PG_INT_MAX, DbId
from app import config
from app.auth import current_role
from app.db import get_db
from app.security import (UserContext, apply_field_visibility, get_current_user_context,
                          is_field_hidden, is_scoped_sales, record_access_log, require_page)
from app.services import purchase_analysis, purchase_analytics, purchase_buyer_ranks, purchase_query
from app.services import purchase_analytics_cube as pcube
from app.services import purchase_return_cost

router = APIRouter(prefix="/purchases", tags=["purchases"])


def _guard_supplier_filter(ctx: UserContext, supplier: str | None) -> None:
    if purchase_query.supplier_filter_denied(ctx, supplier):
        raise HTTPException(status_code=403, detail="当前账号无供应商权限，不能按供应商筛选")


@router.get("/recent")
def recent(
    q: str | None = Query(None, description="型号/描述/品牌关键词"),
    days: int = Query(30, ge=1, le=3660),
    supplier: str | None = Query(None),
    status: str | None = Query(None, description="流程状态过滤：留空=仅已生效；'全部'=不限；或具体状态(已取消/进行中/草稿/已生效)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchases")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    _guard_supplier_filter(ctx, supplier)
    record_access_log(ctx, "recent", "purchases",
                      {"q": q, "days": days, "supplier": supplier, "status": status})
    data = purchase_query.recent_purchases(db, ctx, q=q, days=days,
                                           supplier=supplier, page=page,
                                           page_size=page_size, status=status)
    return apply_field_visibility(data, ctx)


@router.get("/cancellation-stats")
def cancellation_stats(
    granularity: str = Query("month", description="统计粒度：month/quarter/year"),
    days: int | None = Query(None, ge=1, le=3660, description="仅统计近 N 天；留空=全部历史"),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchases")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """采购单按期间×状态统计：多少单被取消/作废（采购未成功）。供宋总按月/季/年看趋势。"""
    record_access_log(ctx, "cancellation_stats", "purchases",
                      {"granularity": granularity, "days": days})
    data = purchase_analysis.cancellation_stats(db, ctx, granularity=granularity, days=days)
    return apply_field_visibility(data, ctx)


@router.get("/analysis")
def analysis(
    days: int = Query(7, ge=1, le=366, description="时间窗（天）"),
    exclude_designated: bool = Query(True, description="排除指定采购（大额批量补库）"),
    freq_threshold: int = Query(3, ge=1, le=100, description="频发判定次数阈值"),
    q: str | None = Query(None, description="型号/描述/品牌关键词"),
    supplier: str | None = Query(None),
    purchaser: str | None = Query(None),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchases")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """采购分析面板：逐型号频次/总量/逐日/价格/来源拆分 + KPI 概览 + 来源构成。"""
    _guard_supplier_filter(ctx, supplier)
    record_access_log(ctx, "analysis", "purchases", {"days": days, "q": q})
    data = purchase_analysis.analysis(
        db, ctx, days=days, exclude_designated=exclude_designated,
        freq_threshold=freq_threshold, q=q, supplier=supplier, purchaser=purchaser)
    return apply_field_visibility(data, ctx)


@router.get("/analysis/part")
def analysis_part(
    part_id: int = Query(..., ge=1, description="型号 part_id（主排行行展开）"),
    days: int = Query(7, ge=1, le=366),
    exclude_designated: bool = Query(True, description="与主排行一致，默认排除指定采购"),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchases")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """单型号逐笔采购（横向比价：谁采的/哪家/含税未税/多少钱）。"""
    record_access_log(ctx, "analysis_part", "purchases", {"part_id": part_id, "days": days})
    data = purchase_analysis.part_purchases(
        db, ctx, part_id=part_id, days=days, exclude_designated=exclude_designated)
    return apply_field_visibility(data, ctx)


# ------------------------------------------------------------------ 采购分析（D-39）

_GROUP_BY_PATTERN = "^(source_type|purchaser|salesperson|customer|category|pn|month|day)$"


def _analytics_common(
    date_from: date | None = Query(None, description="起始日期（闭区间，含当日）；不传=全部"),
    date_to: date | None = Query(None, description="结束日期（闭区间，含当日）；不传=全部"),
    source_type: list[str] = Query([], description="采购类型多选（source_type_raw 原值精确匹配）"),
    purchaser: list[str] = Query([], description="采购员多选（精确匹配）"),
    salesperson: list[str] = Query([], description="关联销售单销售人员多选"),
    customer_id: list[DbId] = Query([], description="关联销售单客户 id 多选（1..2^31-1）"),
    category: list[str] = Query([], description="分类多选（dim_part.category_major；「未分类」为哨兵值）"),
    supplier: str | None = Query(None, max_length=200, description="供应商名称包含（字面值）"),
    order_no: str | None = Query(None, max_length=64, description="采购单号包含（字面值）"),
    linked_sales_order_no: str | None = Query(None, max_length=64, description="销售单号包含（字面值）"),
) -> dict:
    """采购分析共用筛选（日期预设由前端折算，后端只收 date_from/date_to）。"""
    return {
        "date_from": date_from, "date_to": date_to,
        "source_type": source_type, "purchaser": purchaser,
        "salesperson": salesperson, "customer_id": customer_id,
        "category": category,
        "supplier": supplier, "order_no": order_no,
        "linked_sales_order_no": linked_sales_order_no,
    }


def _guard_customer_filter(filters: dict, ctx: UserContext,
                           group_by: str | None = None) -> None:
    """data_customer 不可见时不允许按客户筛选/分组/下钻（dashboard 同款 fail-closed；
    本页面向老板/管理员的全程口径，不像 dashboard 给 scoped sales 留口）。"""
    hidden = is_field_hidden(ctx, "customer_id")
    _guard_supplier_filter(ctx, filters.get("supplier"))
    if hidden and filters["customer_id"]:
        raise HTTPException(status_code=403, detail="当前账号无客户信息权限，不能按客户筛选")
    if hidden and group_by == "customer":
        raise HTTPException(status_code=403, detail="当前账号无客户信息权限，不能按客户分组")


def _guard_scoped(ctx: UserContext) -> None:
    """own_customers_only 收紧账号不进本页：分析查询是全公司聚合，没有按客户收紧的
    数据面，fail-closed（比 dashboard 更严——那边明细本身按 scope 裁剪过）。

    角色硬校验（2026-10-22 轮复审新增）：仅 admin/boss 可访问——页面键控制菜单，
    角色硬界控制数据面；purchaser / readonly 即使被显式授予 ``page_purchase_analytics``
    也 403。ENABLE_RBAC=False（PHASE1 旁路）不受影响。"""
    if config.ENABLE_RBAC and ctx.role not in ("admin", "boss"):
        raise HTTPException(status_code=403, detail="采购分析仅限管理员与老板访问")
    if is_scoped_sales(ctx):
        raise HTTPException(status_code=403, detail="采购分析为全公司口径页面，收紧账号不可访问")


def _run(fn):
    """服务层 FilterValidationError（越过了 Query pattern 兜底的非法参数）→ 422。"""
    try:
        return fn()
    except purchase_analytics.FilterValidationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.get("/analytics/options")
def analytics_options(
    selected_customer_id: list[DbId] = Query([], max_length=ANALYTICS_PAGE_SIZE_MAX,
                                                description="补齐已选客户名称，最多200个合法id"),
    customer_q: str = Query("", max_length=200, description="客户名称包含搜索（字面值）"),
    customer_page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    customer_page_size: int = Query(200, ge=1, le=ANALYTICS_PAGE_SIZE_MAX),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """采购分析筛选取值；客户按名称/id稳定排序，可搜索/分页，每页最多200项。

    客户候选沿用 summary 的身份规则与 data_customer 权限，不汇总金额。
    """
    _guard_scoped(ctx)
    record_access_log(ctx, "analytics_options", "purchases/analytics", {})
    data = purchase_analytics.options(
        db, ctx, customer_q=customer_q, customer_page=customer_page,
        customer_page_size=customer_page_size, selected_customer_ids=selected_customer_id)
    return apply_field_visibility(data, ctx)


@router.get("/analytics/return-costs")
def analytics_return_costs(
    year: int = Query(..., ge=2000, le=2100),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    _guard_scoped(ctx)
    if is_field_hidden(ctx, "cost_amount"):
        raise HTTPException(403, "当前账号无采购成本权限")
    record_access_log(ctx, "analytics_return_costs", "purchases/analytics", {"year": year})
    return {"year": year, "items": purchase_return_cost.monthly_costs(db, year)}


@router.get("/analytics/summary")
def analytics_summary(
    filters: dict = Depends(_analytics_common),
    group_by: str = Query("source_type", pattern=_GROUP_BY_PATTERN,
                          description="分组维度；category 与 pn 为行级口径"),
    groups_page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    groups_page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """KPI + 分组汇总（三口径一次全返回；分组合计=KPI，供前端核对）。"""
    _guard_scoped(ctx)
    _guard_customer_filter(filters, ctx, group_by=group_by)
    record_access_log(ctx, "analytics_summary", "purchases/analytics", dict(filters))
    data = _run(lambda: purchase_analytics.summary(
        db, ctx, group_by=group_by, groups_page=groups_page,
        groups_page_size=groups_page_size, **filters))
    return apply_field_visibility(data, ctx)


def _scope_guard(filters, ctx, raw_scope, axes=(), metric="orders"):
    _guard_scoped(ctx)
    _guard_customer_filter(filters, ctx)
    scope = _run(lambda: pcube.parse_scope(raw_scope))
    _run(lambda: pcube.guard_dimensions(ctx, axes, scope, metric))
    return scope


@router.get("/analytics/cube")
def analytics_cube(
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    row: str | None = Query(None, max_length=32),
    column: str | None = Query(None, max_length=32),
    metric: str = Query("amount", max_length=16),
    basis: str = Query("paid", pattern="^(paid|inc|ex)$"),
    page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    page_size: int = Query(10, ge=1, le=100),
    column_page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    column_size: int = Query(10, ge=1, le=30),
    compare: bool = False,
    sort: str = Query("desc", pattern="^(asc|desc|key|absolute|increase|decrease)$"),
    value_max: float | None = Query(None, allow_inf_nan=False),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
):
    exact = _scope_guard(filters, ctx, scope, [k for k in (row, column) if k], metric)
    record_access_log(
        ctx, "analytics_cube", "purchases/analytics", {"row": row, "column": column, "metric": metric}
    )
    return _run(
        lambda: pcube.cube(
            db,
            ctx,
            filters,
            exact,
            row=row,
            column=column,
            metric=metric,
            basis=basis,
            page=page,
            page_size=page_size,
            column_page=column_page,
            column_size=column_size,
            compare=compare,
            sort=sort,
            value_max=value_max,
        )
    )


@router.get("/analytics/buyer-ranks")
def analytics_buyer_ranks(
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    metric: str = Query("orders", pattern="^(orders|amount|qty|lines|pns|suppliers)$"),
    basis: str = Query("paid", pattern="^(paid|inc|ex)$"),
    quantity_unit: str | None = Query(None, max_length=16),
    page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
):
    exact = _scope_guard(filters, ctx, scope, ["buyer"], metric)
    record_access_log(ctx, "analytics_buyer_ranks", "purchases/analytics", {"metric": metric, "page": page})
    return _run(lambda: purchase_buyer_ranks.ranks(
        db, ctx, filters, exact, metric=metric, basis=basis, quantity_unit=quantity_unit,
        page=page, page_size=page_size,
    ))


@router.get("/analytics/shared-pns")
def analytics_shared_pns(
    supplier_id: DbId,
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
):
    exact = _scope_guard(filters, ctx, scope, ["supplier"])
    record_access_log(ctx, "analytics_shared_pns", "purchases/analytics", {})
    return _run(lambda: pcube.shared_pns(db, ctx, filters, exact, supplier_id, page, page_size))


@router.get("/analytics/concentration")
def analytics_concentration(
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    unit: str | None = Query(None, max_length=16),
    page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
):
    exact = _scope_guard(filters, ctx, scope, ["supplier"])
    if unit is not None:
        if "unit" in exact and exact["unit"] != unit:
            raise HTTPException(422, "数量单位与选定范围不一致")
        exact["unit"] = unit
    record_access_log(ctx, "analytics_concentration", "purchases/analytics", {})
    return _run(lambda: pcube.concentration(db, ctx, filters, exact, page, page_size))


@router.get("/analytics/orders")
def analytics_orders(
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    group_by: str | None = Query(
        None, pattern=_GROUP_BY_PATTERN, description="与上层分组维度同传，配合 group_key 下钻"
    ),
    group_key: str | None = Query(None, description="分组值（哨兵值/月份 YYYY-MM/日 YYYY-MM-DD）"),
    sort: str = Query("order_date", pattern="^(order_date|amount_inc|amount_ex|amount_paid)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1, le=ANALYTICS_PAGE_MAX),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """分组下钻订单列表（分页+排序，同额/同日按 id 倒序稳定翻页）。"""
    exact = _scope_guard(filters, ctx, scope)
    _guard_customer_filter(filters, ctx, group_by=group_by)
    record_access_log(ctx, "analytics_orders", "purchases/analytics",
                      {**filters, "group_by": group_by, "group_key": group_key,
                       "sort": sort, "order": order, "page": page, "page_size": page_size})
    data = _run(lambda: purchase_analytics.orders(
        db, ctx, scope=exact, group_by=group_by, group_key=group_key, sort=sort, order=order,
        page=page, page_size=page_size, **filters))
    return apply_field_visibility(data, ctx)


def _product_export_cell(products: list[dict]) -> str:
    """产品格与 PN 分组键同一裁法：只去掉普通空格，空了显示 /。

    ``''``、``' '``、``'   '`` 在 SQL 里都是「(空)」组，CSV 不能再各自输出原文。
    tab 与 NBSP 不是这组，必须原样留下，不能收成 /。
    """
    blocks = []
    for product in products or []:
        pn = purchase_analytics._btrim_space(product.get("pn_std") or "") or "/"
        description = (product.get("description") or "").strip()
        blocks.append(f"{pn}\n{description}" if description else pn)
    return "\n\n".join(blocks)


def _purchase_csv(header: list, rows) -> StreamingResponse:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    try:
        buf.write("\ufeff")
        writer.writerow(header)
        for row in rows:
            writer.writerow([safe_formula_text(v) for v in row])
    except ExportTextTooLong as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    return StreamingResponse(
        iter([buf.getvalue().encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="purchase-orders.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/analytics/orders/export")
def analytics_orders_export(
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    group_by: str | None = Query(None, pattern=_GROUP_BY_PATTERN),
    group_key: str | None = Query(None),
    sort: str = Query("order_date", pattern="^(order_date|amount_inc|amount_ex|amount_paid)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
):
    """采购订单 CSV（D-0055）：与列表同筛选同有效排序；超限 413，不截断。"""
    exact = _scope_guard(filters, ctx, scope)
    _guard_customer_filter(filters, ctx, group_by=group_by)
    record_access_log(ctx, "analytics_orders_export", "purchases/analytics", {
        **filters, "group_by": group_by, "group_key": group_key, "sort": sort, "order": order,
    })
    total, items = _run(lambda: purchase_analytics.export_orders(
        db, ctx, scope=exact, group_by=group_by, group_key=group_key, sort=sort, order=order, **filters))
    if total > purchase_analytics.EXPORT_MAX_ORDERS:
        raise HTTPException(
            status_code=413,
            detail=f"共 {total} 单，超过导出上限 {purchase_analytics.EXPORT_MAX_ORDERS}，请收窄区间或筛选",
        )
    hide_cost = is_field_hidden(ctx, "amount_paid")
    hide_customer = is_field_hidden(ctx, "customer")
    hide_supplier = is_field_hidden(ctx, "supplier")
    columns = [
        ("order_date", "采购日期"),
        ("order_no", "采购单号"),
        ("linked_sales_order_no", "销售单号"),
        ("source_type", "采购类型"),
        ("purchaser", "采购员"),
        ("salesperson", "销售人员"),
    ]
    if not hide_customer:
        columns.append(("customer", "客户"))
    if not hide_supplier:
        columns.append(("supplier", "供应商"))
    columns.append(("products", "采购产品"))
    if not hide_customer:
        columns.append(("project_names", "项目名称"))
    columns.append(("lines", "明细行数"))
    if not hide_cost:
        columns.extend([
            ("amount_inc", "含税金额"),
            ("amount_ex", "不含税金额"),
            ("amount_paid", "实付金额"),
            ("nominal_side", "名义侧"),
        ])

    def cell(item, key):
        if key == "products":
            return _product_export_cell(item.get("products") or [])
        if key == "project_names":
            names = item.get("project_names") or []
            return "\n".join(names) if names else "/"
        if key == "linked_sales_order_no":
            return item.get(key) or "/"
        return item.get(key)

    rows = ([cell(item, key) for key, _label in columns] for item in items)
    return _purchase_csv([label for _key, label in columns], rows)


@router.get("/analytics/pn-boards")
def analytics_pn_boards(
    filters: dict = Depends(_analytics_common),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """采购 PN 紧凑双榜（D-0055）。与表格分页无关。"""
    _guard_scoped(ctx)
    _guard_customer_filter(filters, ctx)
    record_access_log(ctx, "analytics_pn_boards", "purchases/analytics", dict(filters))
    data = _run(lambda: purchase_analytics.pn_boards(db, ctx, **filters))
    return apply_field_visibility(data, ctx)


@router.get("/analytics/orders/{order_id}")
def analytics_order_detail(
    order_id: int = Path(..., ge=1, le=PG_INT_MAX),
    filters: dict = Depends(_analytics_common),
    scope: str | None = Query(None, max_length=4096),
    category: list[str] = Query([], description="传入时行按分类过滤并附 category_matched 汇总"),
    pn: str | None = Query(None, max_length=200, description="PN 分组下钻键，与分组表达式同一真值"),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """订单明细（自有实现，不依赖 page_boss_board）：单头三口径 + 单头批次行。"""
    exact = _scope_guard(filters, ctx, scope)
    record_access_log(ctx, "analytics_order_detail", "purchases/analytics",
                      {"order_id": order_id, "category": category, "pn": pn})
    data = _run(lambda: purchase_analytics.order_detail(db, order_id, ctx, category=category, pn=pn,
        scope=exact, filters=filters if exact or any(v for k,v in filters.items() if k!="category") else None))
    if data is None:
        raise HTTPException(status_code=404, detail="订单不存在或不是已生效采购单")
    return apply_field_visibility(data, ctx)


@router.get("/analytics/chart-sample")
def analytics_chart_sample(
    scope: str | None = Query(None, max_length=4096),
    filters: dict = Depends(_analytics_common),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    from app.services.purchase_document_preview import chart_sample

    exact = _scope_guard(filters, ctx, scope)
    record_access_log(ctx, "analytics_chart_sample", "purchases/analytics", {})
    return _run(lambda: chart_sample(db, filters, exact))


@router.get("/analytics/document-preview")
def analytics_document_preview(
    order_id: DbId | None = None,
    sales_no: str | None = Query(None, min_length=1, max_length=64),
    scope: str | None = Query(None, max_length=4096),
    filters: dict = Depends(_analytics_common),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """预览当前筛选范围内该单的可见采购货品、分类及各单位数量。"""
    from app.services.purchase_document_preview import preview
    _guard_scoped(ctx)
    _guard_customer_filter(filters, ctx)
    record_access_log(ctx, "analytics_document_preview", "purchases/analytics", {"order_id": order_id})
    return apply_field_visibility(_run(lambda: preview(
        db, ctx, filters, scope, order_id=order_id, sales_no=sales_no)), ctx)


@router.get("/analytics/product-options")
def analytics_product_options(
    axis: str = Query(pattern="^(pn|pool|unit)$"),
    q: str = Query("", max_length=200),
    scope: str | None = Query(None, max_length=8192),
    filters: dict = Depends(_analytics_common),
    db: Session = Depends(get_db),
    _: str = Depends(current_role),
    _page: None = Depends(require_page("page_purchase_analytics")),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """查询当前经营范围的型号（含描述）、有效互通池或计量单位。"""
    from app.services import purchase_analytics_cube, purchase_product_options
    _guard_scoped(ctx)
    _guard_customer_filter(filters, ctx)
    return _run(lambda: purchase_product_options.choices(
        db, ctx, filters, purchase_analytics_cube.parse_scope(scope), axis, q))
