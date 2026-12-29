"""项目合同额、回款与成本率的比较口径。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.business_time import business_today


def sort_project_ids_by_cost_ratio(
    project_ids: list[str],
    *,
    cost_bundles: dict,
    contracts: dict,
) -> list[str]:
    """Use the same cost bundle and contract snapshot as the project card.

    Unknown ratios (no positive contract amount or no resolved cost bundle) are
    deliberately last; project IDs provide a deterministic final tie-breaker.
    """

    return order_by_ratio(project_ids, {
        pid: sort_ratio(cost_bundles.get(pid), contracts.get(pid)) for pid in project_ids
    })


def sort_ratio(bundle: dict | None, contract: dict | None) -> Decimal | None:
    """直接排序、共享排序和脏项目补算均使用未舍入到展示位数的同一比值。"""
    contract = contract or {}
    bundle = bundle or {}
    amount = contract.get("amount_inc_tax")
    if (
        contract.get("contract_incomplete")
        or not amount
        or Decimal(str(amount)) <= 0
        or bundle.get("state") not in {"ready", "partial", "stale"}
    ):
        return None
    value = bundle.get("value") or {}
    # partial 且覆盖率为 0 = 所有行都缺价；known_amount=0 只是聚合单位元，
    # 不是可排序的真实成本率。0 行项目的 ready+0 仍是合法零成本。
    if bundle.get("state") == "partial" and not value.get("coverage_pct"):
        return None
    known = value.get("known_amount")
    if known is None:
        return None
    return Decimal(str(known)) / Decimal(str(amount))


def order_by_ratio(project_ids: list[str], ratios: dict[str, Decimal | None]) -> list[str]:
    return sorted(
        project_ids,
        key=lambda pid: (ratios[pid] is None, -(ratios[pid] or Decimal(0)), pid),
    )


def card_collections(
    db: Session, project_ids: list[str], *, as_of: date | None = None,
) -> dict[str, Decimal]:
    """回款预览 = 每份合同最新 confirmed 月度累计快照之和（REQUIREMENTS #30）。"""
    from app.models.maintenance_project_operations import MaintenanceCollectionSnapshot

    if not project_ids:
        return {}
    rows = db.execute(
        select(MaintenanceCollectionSnapshot)
        .where(
            MaintenanceCollectionSnapshot.project_id.in_(project_ids),
            MaintenanceCollectionSnapshot.status == "confirmed",
            MaintenanceCollectionSnapshot.report_month <= (as_of or business_today()),
        )
        .order_by(MaintenanceCollectionSnapshot.report_month)
    ).scalars()
    latest: dict[tuple[str, str], MaintenanceCollectionSnapshot] = {}
    for snapshot in rows:
        latest[(snapshot.project_id, snapshot.project_contract_id)] = snapshot
    out: dict[str, Decimal] = {}
    for (pid, _), snapshot in latest.items():
        out[pid] = (out.get(pid) or Decimal(0)) + snapshot.cumulative_amount
    return out


def paid(contract: dict | None, collected: Decimal | None) -> bool:
    if not contract or contract.get("contract_incomplete"):
        return False
    amount = contract.get("amount_inc_tax")
    return amount is not None and amount > 0 and collected is not None and collected >= amount
