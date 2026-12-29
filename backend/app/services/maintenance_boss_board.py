"""维保展示板聚合服务（plan v1.3 M3-1/M3-4/M3-5）。

首屏五段：来源健康 → 本期变化 → 需关注事项 → 全项目分页列表 → 单据/PN 证据下钻。

两条硬约束：
1. **六态信封**（§4.6）：restricted / not_imported / partial / ready / stale / error。
   not_imported / restricted / error 一律不带 value（前端绝不渲染 0，铁律 5）；
   restricted 与 ready 的键集合完全一致（防「字段存在性」侧信道）。
2. **状态列白名单**（铁律 3）：聚合只允许引用 AGGREGATE_SOURCE_COLUMNS 中的列；
   28 个流转状态列禁止进入任何聚合表达式，由单测锁死交集为空。
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.business_time import business_today
from app.security import UserContext
from app.services import (
    maintenance_board_store as board_store,
    maintenance_boss_facts,
    maintenance_source_health,
)
from app.services.maintenance_quantity_summary import (
    project_quantities,
    serialize_with_quantities,
)
from app.services.maintenance_return_request_summary import (
    ReturnSummaryError,
    summarize_demand_returns,
)
from app.services.maintenance_board.attention import (
    ATTENTION_KINDS,
    ATTENTION_RANKING,
    attention,
)
from app.services.maintenance_board.budget import (
    attention_budget as _attention_budget,
    budget_overspend_stats as _budget_overspend_stats,
)
from app.services.maintenance_board.cards import render_cards, unassigned_card
from app.services.maintenance_board.contracts import card_contracts as _card_contracts
from app.services.maintenance_board.costs import (
    bundle_from_row as _bundle_from_row,
    card_cost_ex_tax as _card_cost_ex_tax,
    cost_bundle as _cost_bundle,
    cost_bundles_by_project as _cost_bundles_by_project,
    cost_columns as _cost_columns,
)
from app.services.maintenance_board.finance import (
    card_collections as _card_collections,
    order_by_ratio as _order_by_ratio,
    paid as _paid,
    sort_ratio as _sort_ratio,
    sort_project_ids_by_cost_ratio,
)
from app.services.maintenance_board.lines import (
    order_exists,
    order_lines,
    order_project_id,
    project_exists,
)
from app.services.maintenance_board.metrics import (
    card_expense_and_requisition_costs as _card_expense_and_requisition_costs,
    card_procured_qty as _card_procured_qty,
    card_receipt_rates as _card_receipt_rates,
    card_salesperson_modes as _card_salesperson_modes,
    pre_delivery_counts as _pre_delivery_counts,
)
from app.services.maintenance_board.orders import query_project_orders
from app.services.maintenance_board.overview import (
    FACT_FIELDS,
    project_window_counts as _project_window_counts,
    health,
    wbdd_imported,
    summary,
)
from app.services.maintenance_board.paging import select_page
from app.services.maintenance_board.rules import (
    AGGREGATE_SOURCE_COLUMNS,
    BUSINESS_TYPE_CODES,
    BUSINESS_TYPE_FILTER_PATTERN,
    BUSINESS_TYPE_LABELS,
    BoardCostContractNotPermitted,
    BoardSortNotPermitted,
    CARD_STATUSES,
    PROCURED_QTY_COLUMNS,
    STATUS_ONLY_COLUMNS,
    UNASSIGNED_BUCKET,
    FULL_LIFETIME_START as _FULL_LIFETIME_START,
    SORTS,
    business_type_clause as _business_type_clause,
    business_type_code,
    can_view_contract,
    can_view_cost,
    card_status,
    error,
    not_imported,
    partial,
    previous_window,
    ready,
    resolve_window,
    restricted,
)
from app.services.maintenance_board.selection import project_filters, restrict_lifecycle


__all__ = [
    "AGGREGATE_SOURCE_COLUMNS",
    "ATTENTION_KINDS",
    "ATTENTION_RANKING",
    "BUSINESS_TYPE_CODES",
    "BUSINESS_TYPE_FILTER_PATTERN",
    "BUSINESS_TYPE_LABELS",
    "BoardCostContractNotPermitted",
    "BoardSortNotPermitted",
    "CARD_STATUSES",
    "FACT_FIELDS",
    "PROCURED_QTY_COLUMNS",
    "ProjectInputs",
    "STATUS_ONLY_COLUMNS",
    "UNASSIGNED_BUCKET",
    "_FULL_LIFETIME_START",
    "_attention_budget",
    "_budget_overspend_stats",
    "_bundle_from_row",
    "_business_type_clause",
    "_card_contracts",
    "_card_expense_and_requisition_costs",
    "_card_receipt_rates",
    "_cost_bundle",
    "_cost_columns",
    "_paid",
    "_sort_ratio",
    "attention",
    "business_type_code",
    "can_view_contract",
    "can_view_cost",
    "card_status",
    "error",
    "health",
    "not_imported",
    "order_exists",
    "order_lines",
    "order_project_id",
    "partial",
    "previous_window",
    "project_exists",
    "project_orders",
    "projects",
    "ready",
    "resolve_window",
    "restricted",
    "sort_project_ids_by_cost_ratio",
    "summary",
    "wbdd_imported",
]

logger = logging.getLogger(__name__)


class ProjectInputs:
    """一个请求内，期限桶、排序与卡片共用已查的金额。缺行和脏行只批量回源一次。"""

    def __init__(
        self, db: Session, window: tuple[date, date], today: date, *, shared: bool = False,
    ):
        self.db = db
        self.window = window
        self.today = today
        self.shared = shared
        self._signals: dict[str, tuple[bool, Decimal | None]] = {}
        self._checked: set[str] = set()
        self._contracts: dict = {}
        self._collections: dict = {}
        self._costs: dict = {}

    def _missing(self, ids: list[str]) -> list[str]:
        # 期限桶会放宽业务类型以计算隐藏数，之后排序的项目是其子集。
        unchecked = [pid for pid in ids if pid not in self._checked]
        if self.shared and unchecked:
            self._signals.update(board_store.load_signals(
                self.db, today=self.today, project_ids=unchecked,
            ))
            self._checked.update(unchecked)
        return [pid for pid in ids if pid not in self._signals]

    def _finance(self, ids: list[str], *, costs: bool, collections: bool) -> None:
        # 无合同、无回款也属于已查过，不能在渲染时重复查询。
        missing = [pid for pid in ids if pid not in self._contracts]
        if missing:
            contracts = _card_contracts(self.db, missing, as_of=self.today)
            self._contracts.update((pid, contracts.get(pid)) for pid in missing)
        if collections:
            missing = [pid for pid in ids if pid not in self._collections]
            if missing:
                amounts = _card_collections(self.db, missing, as_of=self.today)
                self._collections.update((pid, amounts.get(pid)) for pid in missing)
        if costs:
            missing = [pid for pid in ids if pid not in self._costs]
            if missing:
                self._costs.update(_cost_bundles_by_project(
                    self.db, window=self.window, project_ids=missing, can_cost=True,
                ))

    def paid_ids(self, ids: list[str]) -> set[str]:
        missing = self._missing(ids)
        self._finance(missing, costs=False, collections=True)
        paid = {pid for pid in ids if pid in self._signals and self._signals[pid][0]}
        paid.update(pid for pid in missing if _paid(
            self._contracts[pid], self._collections[pid],
        ))
        return paid

    def ordered_ids(self, ids: list[str]) -> list[str]:
        missing = self._missing(ids)
        self._finance(missing, costs=True, collections=False)
        ratios = {
            pid: self._signals[pid][1] if pid in self._signals
            else _sort_ratio(self._costs[pid], self._contracts[pid])
            for pid in ids
        }
        return _order_by_ratio(ids, ratios)

    def page(
        self, ids: list[str], *, wbdd_ready: bool, can_cost: bool, can_contract: bool,
    ) -> dict[str, dict]:
        rows = {}
        if self.shared and ids:
            clean = board_store.load_rows(self.db, today=self.today, project_ids=ids)
            rows = {pid: board_store.decode_payload(row.payload) for pid, row in clean.items()}
        missing = [pid for pid in ids if pid not in rows]
        if missing:
            rows.update(self._query(
                missing, wbdd_ready=wbdd_ready, can_cost=can_cost, can_contract=can_contract,
            ))
        return rows

    def _query(
        self, ids: list[str], *, wbdd_ready: bool, can_cost: bool, can_contract: bool,
    ) -> dict[str, dict]:
        """直查、快照构建、缺失回源共用同一组批量聚合。"""
        db, window = self.db, self.window
        self._finance(ids, costs=can_cost, collections=can_contract)
        rates = _card_receipt_rates(db, ids, date_from=window[0], date_to=window[1])
        counts = _project_window_counts(db, window, ids)
        quantities = project_quantities(db, ids, wbdd_ready=wbdd_ready)
        facts = maintenance_boss_facts.project_totals(db, project_ids=ids)
        pre_delivery = _pre_delivery_counts(db, ids)
        procured = _card_procured_qty(db, window, ids)
        cost_ex = _card_cost_ex_tax(db, window, ids) if can_cost else {}
        expenses, requisitions = (
            _card_expense_and_requisition_costs(db, ids, as_of=self.today)
            if can_cost else ({}, {})
        )
        sales_modes = _card_salesperson_modes(db, ids)
        return {
            pid: {
                "receipt_rate": rates[pid],
                "counts": counts.get(pid, (0, 0)),
                "quantities": quantities[pid],
                "cost": self._costs.get(pid),
                "facts": facts.get(pid),
                "pre_delivery": pre_delivery.get(pid, 0),
                "contract": self._contracts[pid],
                "procured": procured.get(pid),
                "collected": self._collections.get(pid),
                "cost_ex": cost_ex.get(pid),
                "expense": expenses.get(pid),
                "requisition": requisitions.get(pid),
                "sales_mode": sales_modes.get(pid),
            }
            for pid in ids
        }


def _payment_complete_ids(db: Session, project_ids: list[str]) -> set[str]:
    """回款已完成项目集合（2026-09-04 客户反馈：收满回款的项目不用再盯）。

    判定与卡片「回款 / 合同总额（含税）」完全同源——直接复用 _card_contracts /
    _card_collections，绝不另写一份 SQL（两处口径漂移会让桶和卡片各说各话）：
    合同事实完整（⾮不完整/共用/重复/缺额）且总额 > 0，且已回款 ≥ 合同总额
    （超额回款也算完成）。合同事实不完整或⽆回款快照的项目不判定，留在原期限桶。
    """
    if not project_ids:
        return set()
    contracts = _card_contracts(db, project_ids)
    collections = _card_collections(db, project_ids)
    return {pid for pid in project_ids if _paid(contracts.get(pid), collections.get(pid))}


def projects(
    db: Session,
    *,
    user_ctx: UserContext,
    page: int = 1,
    page_size: int = 20,
    lifecycle: str = "all",
    sort: str = "name",
    q_text: str | None = None,
    has_activity: bool | None = None,
    card_status_filter: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    business_type: str = "all",
    allowed_project_ids: set[str] | None = None,
) -> dict:
    """全项目分页列表 + 未归属桶（§4.5）。

    项目集合口径：全量项目（不按窗口过滤）＋未归属桶；窗口只影响 has_activity_in_window
    与本期计数。allowed_project_ids 非空时收敛到该范围（M0-B「本人项目」案）。
    """
    if sort not in SORTS:
        sort = "name"
    can_cost = can_view_cost(user_ctx)
    can_contract = can_view_contract(user_ctx)
    if sort == "known_cost" and not can_cost:
        raise BoardSortNotPermitted()
    if sort == "cost_ratio" and not (can_cost and can_contract):
        raise BoardCostContractNotPermitted()
    if card_status_filter in CARD_STATUSES and not (can_cost and can_contract):
        raise BoardCostContractNotPermitted()
    # 生命周期由 canonical period 在请求业务日动态派生；数据库列只是最近一次
    # 写入的兼容快照，不能参与跨日筛选或返回。
    today = business_today()
    # 项目卡默认展示“该项目全生命周期”，与下钻需求单的全历史母集一致。
    # 旧默认 YTD 会让 223 个只有往年需求的生产项目卡显示 0，却能在下钻看到单据。
    window = (
        (_FULL_LIFETIME_START, today)
        if date_from is None and date_to is None
        else resolve_window(date_from, date_to)
    )

    # 排序、分页和卡片分次读取，必须处于同一事务快照。显式时间窗沿用直查。
    shared = (
        db.info.get("maintenance_snapshot") is True
        and date_from is None and date_to is None
        and db.connection().get_isolation_level() == "REPEATABLE READ"
    )
    inputs = ProjectInputs(db, window, today, shared=shared)

    filters, business_type_clause = project_filters(
        allowed_project_ids=allowed_project_ids, business_type=business_type, q_text=q_text,
    )
    payment_complete_ids = restrict_lifecycle(
        db, filters, today=today, lifecycle=lifecycle, can_contract=can_contract,
        business_type_clause=business_type_clause,
        paid_ids=inputs.paid_ids if shared else (lambda ids: _payment_complete_ids(db, ids)),
    )
    rows, total, business_type_hidden = select_page(
        db, filters, business_type_clause=business_type_clause, window=window, shared=shared,
        has_activity=has_activity, sort=sort, can_show_budget=can_cost and can_contract,
        ordered_ids_for=inputs.ordered_ids, page=page, page_size=page_size,
    )
    project_ids = [p.project_id for p in rows]
    source_states = board_store.load_sources(db, today) if shared else None
    if source_states is None:
        source_states = maintenance_source_health.source_health(db)["sources"]
    wbdd_ready = source_states["wbdd"]["readiness"] != "not_imported"
    page_inputs = inputs.page(
        project_ids, wbdd_ready=wbdd_ready, can_cost=can_cost, can_contract=can_contract,
    )
    out_rows = render_cards(
        db, rows, page_inputs, source_states, today=today, can_cost=can_cost,
        can_contract=can_contract, user_ctx=user_ctx, payment_complete_ids=payment_complete_ids,
    )
    # 未归属桶恒为一行（不静默丢单）：仅全范围账号可见（未归属单无「本人」范围）。
    # 搜索/生命周期筛选下不注入——桶不是搜索命中项，混入会污染结果集。
    # 业务类型筛选下同样不注入：桶不是项目、没有业务类型，混进来会污染语义。
    if (
        allowed_project_ids is None
        and page == 1
        and not q_text
        and lifecycle == "all"
        and business_type_clause is None
    ):
        out_rows.insert(0, unassigned_card(
            db, window, wbdd_ready=wbdd_ready, can_cost=can_cost, can_contract=can_contract,
        ))
    if card_status_filter in CARD_STATUSES:
        # 三态只由成本率决定（#43）。这里在**取完当页后**过滤而不是下推 SQL：
        # 口径必须与卡片显示的完全一致，两处各写一份迟早会漂。代价是筛选态下
        # 分页是「页内过滤」，total 如实回传过滤前的口径，前端据 rows 长度续拉。
        out_rows = [r for r in out_rows if r.get("card_status") == card_status_filter]
    return {
        "rows": out_rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "sort": sort,
        "sort_applied": sort,
        "business_type": business_type,
        "business_type_hidden": business_type_hidden,
        "window": {"from": window[0].isoformat(), "to": window[1].isoformat()},
    }


def _return_summaries(db: Session, rows, project_id: str, unassigned: bool):
    # API 已校验项目权限且每页最多 200 单；只为当前页批量富化。
    return_summary_error = None
    try:
        # Connection savepoint 隔离数据库错误，不隐式 flush 或回滚主体事务。
        with db.no_autoflush, db.connection().begin_nested():
            summaries = summarize_demand_returns(
                db, source_order_ids=[order.raw_order_id for order in rows],
                allowed_project_ids=None if unassigned else {project_id},
            )
            return_summaries = serialize_with_quantities(db, summaries)
    except ReturnSummaryError:
        logger.exception(
            "project orders return summary unavailable",
            extra={"project_id": project_id, "order_count": len(rows)},
        )
        return_summaries = {}
        return_summary_error = "summary_unavailable"
    return return_summaries, return_summary_error


def project_orders(
    db: Session,
    *,
    user_ctx: UserContext,
    project_id: str,
    page: int = 1,
    page_size: int = 20,
    contract_no: str | None = None,
    selected_source_order_id: str | None = None,
) -> dict:
    return query_project_orders(
        db, user_ctx=user_ctx, project_id=project_id, page=page, page_size=page_size,
        contract_no=contract_no, selected_source_order_id=selected_source_order_id,
        return_summary=_return_summaries,
    )
