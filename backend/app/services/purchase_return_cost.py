"""从已生效的直采直退单读取每月成本，不连接采购或发货明细。"""

from datetime import date

from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from app.models.warehouse_analytics import WarehouseAnalyticsDocument as Document


def monthly_costs(db: Session, year: int) -> list[dict]:
    month = cast(func.date_trunc("month", Document.business_date), Date)
    query = (
        select(
            month.label("month"),
            func.sum(Document.return_cost_amount).label("cost_amount"),
            func.count().label("orders"),
            (func.count() - func.count(Document.return_cost_amount)).label("missing_amount_orders"),
        )
        .where(
            Document.source == "direct",
            Document.status == "已生效",
            Document.business_date >= date(year, 1, 1),
            Document.business_date < date(year + 1, 1, 1),
        )
        .group_by(month)
        .order_by(month)
    )
    return [
        {
            "month": row.month.strftime("%Y-%m"),
            "cost_amount": format(row.cost_amount, ".2f") if row.cost_amount is not None else None,
            "orders": row.orders,
            "missing_amount_orders": row.missing_amount_orders,
        }
        for row in db.execute(query)
    ]
