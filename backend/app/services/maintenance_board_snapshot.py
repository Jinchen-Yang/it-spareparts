"""D-0087 项目墙共享的全周期计算输入。每次请求独立筛选、分页和授权。"""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.services import maintenance_board_store as store
from app.services import maintenance_boss_board as board


def build_rows(db: Session, project_ids: list[str], today: date) -> list[store.SnapshotRow]:
    """只供重建事务调用。业务日由发布方固定，避免跨日计算后标错日期。"""
    inputs = board.ProjectInputs(db, (board._FULL_LIFETIME_START, today), today)
    sources = db.info.get("building_board_sources")
    ready = sources["wbdd"]["readiness"] != "not_imported" if sources else board.wbdd_imported(db)
    rows = inputs.page(
        project_ids, wbdd_ready=ready, can_cost=True, can_contract=True,
    )
    return [
        store.SnapshotRow(
            project_id=pid,
            payload=store.encode_payload(row),
            paid=board._paid(row["contract"], row["collected"]),
            ratio=board._sort_ratio(row["cost"], row["contract"]),
        )
        for pid, row in rows.items()
    ]
