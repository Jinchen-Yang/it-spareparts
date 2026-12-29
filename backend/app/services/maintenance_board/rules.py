"""项目墙权限、展示状态、筛选口径与日期边界。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_

from app.business_time import business_today
from app.etl import mapping
from app.models.maintenance import FMaintenanceOrder
from app.models.maintenance_project import MaintenanceProject
from app.security import UserContext, is_field_hidden


# 未归属桶的伪项目 ID（§4.5）：与真实 project_id 不可能冲突
UNASSIGNED_BUCKET = "unassigned"

# 业务类型筛选（2026-09-08 客户需求；2026-09-16 新增「拆改配服务」）。客户口径：
# 维保业务类型为整体维保 / 备件维保 / 算力运维 / 拆改配服务；卡墙要能按业务类型筛，
# 且与期限状态**叠加**而不是互斥。
#
# 参数值用 ASCII 码不用中文原文：库里 business_type 是自由文本、无枚举约束，
# 中文直传会把脏值变体带进 URL；其余筛选参数（lifecycle / sort / card_status）
# 也都是 ASCII 正则，保持一致。
#
# **默认不排除任何一档**（后端默认 all、前端默认全选）。2026-09-08 生产只读取证：
# 648 个项目里 647 个 business_type 是 NULL，只有 1 个有值。「默认排除非维保」在
# 今天的生产数据上会筛掉 0 个项目；而为了挡住把「未标注」也排除，会把卡墙筛空
# ——那是 R5「项目不得静默消失」事故。
BUSINESS_TYPE_LABELS: dict[str, str] = {
    "overall": "整体维保",
    "spare": "备件维保",
    "computing": "算力运维",
    "refit": "拆改配服务",
}
# 显式别名表，**不做包含/模糊匹配**：「业务类型含 维保/运维/维修 即维保」正是
# 2026-09-03 被明确否掉的逻辑（「单次维修」正好带「维修」）。别名是可测、可审计的。
_BUSINESS_TYPE_ALIASES: dict[str, frozenset[str]] = {
    code: frozenset({label}) for code, label in BUSINESS_TYPE_LABELS.items()
}
_KNOWN_BUSINESS_LITERALS: frozenset[str] = frozenset(
    literal for names in _BUSINESS_TYPE_ALIASES.values() for literal in names
)
BUSINESS_TYPE_CODES: tuple[str, ...] = (
    "overall",
    "spare",
    "computing",
    "refit",
    "other",
    "unlabeled",
)
_BT = "|".join(BUSINESS_TYPE_CODES)
BUSINESS_TYPE_FILTER_PATTERN = rf"^(all|({_BT})(,({_BT}))*)$"


def business_type_code(value: str | None) -> str:
    """把库里的自由文本归到一个档位；空 / 只有空白 ⇒ unlabeled，有值未命中 ⇒ other。"""
    text = (value or "").strip()
    if not text:
        return "unlabeled"
    for code, literals in _BUSINESS_TYPE_ALIASES.items():
        if text in literals:
            return code
    return "other"


def business_type_clause(spec: str):
    """把 CSV 码串编译成 where 子句；不过滤时返回 None（默认路径 SQL 一条不多）。"""
    if not spec or spec == "all":
        return None
    codes = {code for code in spec.split(",") if code}
    if not codes or codes >= set(BUSINESS_TYPE_CODES):
        return None
    trimmed = func.btrim(MaintenanceProject.business_type)
    blank = or_(
        MaintenanceProject.business_type.is_(None),
        trimmed == "",
    )
    clauses = []
    for code in sorted(codes):
        if code == "unlabeled":
            clauses.append(blank)
        elif code == "other":
            # NULL 在 SQL 三值逻辑下两边都进不去，必须显式排除空值再取补集，
            # 否则 647 个未标注项目会从所有档里一起消失。
            clauses.append(
                and_(
                    MaintenanceProject.business_type.is_not(None),
                    trimmed != "",
                    trimmed.not_in(sorted(_KNOWN_BUSINESS_LITERALS)),
                )
            )
        else:
            clauses.append(trimmed.in_(sorted(_BUSINESS_TYPE_ALIASES[code])))
    return or_(*clauses) if len(clauses) > 1 else clauses[0]


# 铁律 3 白名单：聚合表达式只允许引用这些事实列。
# 需求侧只认 qty/return_qty 与成本回填列；三源事实来自 boss_facts（各自源表）。
AGGREGATE_SOURCE_COLUMNS: frozenset[str] = frozenset(
    {
        # f_maintenance_order
        "raw_order_id",
        "order_no",
        "order_date",
        "project_std",
        "project_raw",
        "data_status",
        # salesperson（2026-08-21 客户反馈）：卡片「销售」与负责人回填的身份列，
        # 仅用于分组取众数（非数值聚合，也非流转状态列），与 project_std 同类。
        "salesperson",
        # f_maintenance_line：数量事实
        "qty",
        "return_qty",
        # f_maintenance_line：成本回填列（recompute 独占写）
        "cost_amount",
        "cost_amount_inc_tax",
        "cost_amount_ex_tax",
        "cost_source",
        "cost_tax_basis",
        "confidence",
        "anomaly_flags",
    }
) | frozenset({"warehouse_shipped_qty", "direct_ship_qty"})
# 「维保备件采购数」的两列（REQUIREMENTS #41，业务 2026-08-16 明文指定公式
# ＝库房发货＋直采直发）。铁律 3 禁止进聚合的状态列，原文枚举的是
# 「已采/待供/待返/领用」——这两列不在其中，且 #41 显式授权按此聚合，
# 故从 STATUS_ONLY_COLUMNS 里豁免这两列，其余 26 列照旧禁止。
PROCURED_QTY_COLUMNS: frozenset[str] = frozenset(
    {
        "warehouse_shipped_qty",
        "direct_ship_qty",
    }
)
# 流转状态列（只展示，永不进聚合）——由 mapping 的明细展示列取前 14 项定义域
STATUS_ONLY_COLUMNS: frozenset[str] = (
    frozenset(mapping.MAINTENANCE_LINE_DISPLAY_FIELDS)
    | frozenset(
        {
            # 头级自报四列同样只展示（M4-4 无判定并排）
            "head_demand_qty",
            "head_purchase_qty",
            "head_shipped_qty",
            "head_returned_qty",
        }
    )
) - PROCURED_QTY_COLUMNS


# ---------------------------------------------------------------- 信封


def ready(value, *, as_of: date | None = None) -> dict:
    return {
        "state": "ready",
        "value": value,
        "as_of": as_of.isoformat() if as_of else None,
    }


def restricted() -> dict:
    """权限不可见：无 value、无 as_of，但键集合与 ready 一致（无侧信道）。"""
    return {"state": "restricted", "value": None, "as_of": None}


def not_imported() -> dict:
    return {"state": "not_imported", "value": None, "as_of": None}


def partial(value, *, as_of: date | None = None, unlinked: int | None = None) -> dict:
    out = ready(value, as_of=as_of)
    out["state"] = "partial"
    out["unlinked"] = unlinked
    return out


def error() -> dict:
    return {"state": "error", "value": None, "as_of": None}


def can_view_cost(user_ctx: UserContext) -> bool:
    from app import permissions as perm

    perms = user_ctx.permissions
    if perms is None:
        perms = perm.template_for(user_ctx.role)
    return bool(perm.runtime_safe(perms).get("data_purchase_cost", False))


def can_view_contract(user_ctx: UserContext) -> bool:
    """合同额/回款/预算/余额归属 data_profit，通过字段级隐藏判定（不按 role）。"""
    return not is_field_hidden(user_ctx, "contract_amount")


# ---------------------------------------------------------------- 时间窗


def resolve_window(date_from: date | None, date_to: date | None) -> tuple[date, date]:
    """默认当年 1-1 至今；字段名 orders_ytd/lines_ytd **不写死年份**。"""
    today = business_today()
    return (date_from or date(today.year, 1, 1), date_to or today)


def previous_window(window: tuple[date, date]) -> tuple[date, date]:
    """环比基期：等长窗口紧邻前移（[start-span, start-1天]）。"""
    start, end = window
    span = end - start
    prev_end = start - timedelta(days=1)
    return (prev_end - span, prev_end)


FULL_LIFETIME_START = date.min


def order_date_in_window(window: tuple[date, date]):
    """Date predicate; lifetime mode also keeps undated demand facts visible."""
    start, end = window
    dated = and_(
        FMaintenanceOrder.order_date >= start,
        FMaintenanceOrder.order_date <= end,
    )
    return (
        or_(FMaintenanceOrder.order_date.is_(None), dated)
        if start == FULL_LIFETIME_START
        else dated
    )


SORTS = {"attention", "orders", "name", "known_cost", "cost_ratio"}


class BoardSortNotPermitted(Exception):
    """成本相关排序需要成本数据权限（不静默降级——降级会通过顺序泄露排名）。"""


class BoardCostContractNotPermitted(Exception):
    """成本率/三态筛选同时依赖成本与合同财务数据，缺任一均不得执行（防侧信道）。"""


# 卡片三态（REQUIREMENTS #35/#43）：成本÷合同额 <80% 绿 / 80–100% 黄 / >100% 红。
# 「需关注」= 提醒 = 黄，不再单列一栏（#43）。
CARD_STATUSES = ("normal", "warning", "alert")
_WARNING_AT = Decimal("80")
_ALERT_AT = Decimal("100")


def card_status(cost_ratio_pct: Decimal | None) -> str | None:
    """算不出来就返回 None（无合同额或无成本）——不拿绿色冒充「健康」（铁律 5）。"""
    if cost_ratio_pct is None:
        return None
    if cost_ratio_pct > _ALERT_AT:
        return "alert"
    if cost_ratio_pct >= _WARNING_AT:
        return "warning"
    return "normal"
