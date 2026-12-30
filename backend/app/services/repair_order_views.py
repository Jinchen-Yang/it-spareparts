"""维修台账、来源授权过滤、状态与重放回执。"""
from __future__ import annotations

import re

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload

from app import permissions
from app.models.maintenance_doc_import import MaintenanceRkdReturnLine
from app.models.maintenance_repair_orders import MaintenanceRepairOrder as Order, MaintenanceRepairOrderLine as Line
from app.models.system import SysUser
from app.schemas.inspection_repair import RepairRole
from app.services.itsp_staff import active_itsp_staff
from app.services.maintenance_project_access import resolve_visible_project_ids
from app.services.repair_order_dispatch import (
    _RETRY_EVENT_PREFIX,
    _RETRY_NOTE_PREFIX,
    _can_see,
    _has_pending,
    _pending,
    account_context,
    display_name,
    roles_for,
    stage,
)

_ORDER_NUMBER = re.compile(r"WX-[0-9]{8}-[0-9]{3,}")


def list_orders(db: Session, account: SysUser, role: RepairRole) -> list[dict]:
    # 版本、承接人和任务条在同一个数据库读取快照中取得。
    stmt = select(Order).options(joinedload(Order.lines))
    if role == "sales":
        stmt = stmt.where(Order.creator_id == account.id)
    if role == "manager":
        stmt = stmt.where(Order.route == "managed", Order.manager_id == account.id)
    if role == "tracker":
        stmt = stmt.where(Order.mode == "external", Order.assignee_id == account.id)
    if role == "technician":
        stmt = stmt.where(or_(
            Order.assignee_id == account.id,
            and_(Order.route == "pool", Order.assignee_id.is_(None), Order.returned.is_(False)),
        ))
    if role == "admin":
        stmt = stmt.where(Order.lines.any(or_(Line.fixed > 0, Line.unfixed > 0)))
    rows = db.scalars(stmt.order_by(Order.created_at.desc(), Order.id.desc())).unique().all()
    return order_payloads(db, [row for row in rows if _can_see(row, account, role)], account, role)


def _source_rows(db: Session, ids: set[str], account: SysUser, role: RepairRole) -> dict:
    if role != "supervisor" or not ids:
        return {}
    ctx = account_context(account)
    if not permissions.page_permission_allowed(role=ctx.role, permission_map=ctx.permissions, page_key="page_maintenance"):
        return {}
    scope = resolve_visible_project_ids(db, ctx)
    stmt = select(MaintenanceRkdReturnLine).where(MaintenanceRkdReturnLine.rkd_line_id.in_(ids))
    if scope is not None:
        stmt = stmt.where(MaintenanceRkdReturnLine.project_id.in_(scope))
    return {row.rkd_line_id: row for row in db.scalars(stmt)}


def replay_payload(db: Session, response: dict, account: SysUser, role: RepairRole) -> dict:
    if role != "supervisor":
        order = db.scalars(
            select(Order).where(Order.id == response["id"]).options(joinedload(Order.lines))
        ).unique().one_or_none()
        if order is None or not _can_see(order, account, role):
            # 成功回执可重试。负责人或可见结果已变化时只报成功的订单号、版本。
            return {"id": response["id"], "version": response["version"], "lines": []}
        if role == "admin":
            return order_payloads(db, [order], account, role)[0]
    ids = {line["sourceReceiptId"] for line in response["lines"] if "sourceReceiptId" in line}
    if not ids:
        return response
    sources = _source_rows(db, ids, account, role)
    source_fields = {"sourceReceiptId", "sourceHeadNo", "sourceVersion", "sourceAvailableQty"}
    return {
        **response,
        "lines": [
            line if line.get("sourceReceiptId") in sources else
            {key: value for key, value in line.items() if key not in source_fields}
            for line in response["lines"]
        ],
    }


def _hide_related_numbers(value: str, hidden: set[str], prefix: str, replacement: str) -> str:
    source = _ORDER_NUMBER.match(value, len(prefix)) if value.startswith(prefix) else None
    if source and source.group() in hidden:
        value = replacement + value[source.end():]
    return _ORDER_NUMBER.sub(lambda match: "已隐藏" if match.group() in hidden else match.group(), value)


def order_payloads(db: Session, orders: list[Order], account: SysUser, role: RepairRole) -> list[dict]:
    if not orders:
        return []
    people_ids = {
        user_id for order in orders
        for user_id in (order.creator_id, order.manager_id, order.assignee_id) if user_id
    }
    # 一次查询取回历史责任人和当前资格。离岗、撤权或切到仅商城都不应让在途单滞留。
    people, staff = {}, {}
    for person, active in db.execute(
        select(SysUser, active_itsp_staff()).where(SysUser.id.in_(people_ids))
        .execution_options(populate_existing=True)
    ):
        people[person.id] = person
        if active and person.deleted_at is None:
            staff[person.id] = roles_for(person)
    # 按岗位列出可见的单据。关系的归属沿用该快照，
    # 避免主管同时换建单人时混用两个时点的权限。
    mask_related = role in {"sales", "manager", "tracker", "technician"}
    visible_order_ids = {order.id for order in orders} if mask_related else set()
    parents_ids = {order.repair_source_line_id for order in orders if order.repair_source_line_id}
    parents = {}
    if parents_ids:
        parent_query = select(Line.id, Line.order_id, Line.position).where(Line.id.in_(parents_ids))
        parents = {
            key: {"orderId": order_id, "line": position}
            for key, order_id, position in db.execute(parent_query)
        }
    source_ids = {
        line.source_receipt_id for order in orders for line in order.lines if line.source_receipt_id
    }
    sources = _source_rows(db, source_ids, account, role)
    payload = []
    for order in orders:
        creator, assignee = people[order.creator_id], people.get(order.assignee_id)
        manager = people.get(order.manager_id)
        parent = parents.get(order.repair_source_line_id)
        note = order.note if role != "admin" else ""
        history = [
            entry for entry in order.history
            if role != "admin" or entry.get("kind", "handoff") == "handoff"
        ]
        if mask_related:
            hidden = {
                retry_id
                for line in order.lines
                for entry in line.dispositions
                if isinstance(retry_id := entry.get("retryOrderId"), str) and retry_id not in visible_order_ids
            }
            if parent and parent["orderId"] not in visible_order_ids:
                hidden.add(parent["orderId"])
                parent = None
            if hidden:
                note = _hide_related_numbers(note, hidden, _RETRY_NOTE_PREFIX, "二次维修")
                history = [
                    {
                        **entry,
                        "event": _hide_related_numbers(entry["event"], hidden, _RETRY_EVENT_PREFIX, "登记二次维修"),
                    }
                    if isinstance(entry.get("event"), str) else entry
                    for entry in history
                ]
        item = {
            "id": order.id, "creator": creator.username, "creatorName": display_name(creator),
            "manager": manager.username if manager else None,
            "managerName": display_name(manager) if manager else None,
            "stage": stage(order, staff),
            "assignee": assignee.username if assignee else None,
            "assigneeName": display_name(assignee) if assignee else None,
            "mode": order.mode, "route": order.route, "returned": order.returned,
            "note": note,
            "version": order.version, "createdAt": order.created_at.isoformat(),
            "history": history,
            "lines": [],
        }
        if parent is not None:
            item["repairSource"] = parent
        for line in order.lines:
            if role == "admin" and not _has_pending(line):
                continue
            fixed, unfixed = line.fixed, line.unfixed
            qty, dispositions = line.qty, line.dispositions
            if role == "admin":
                fixed, unfixed = _pending(line, "fixed"), _pending(line, "unfixed")
                qty, dispositions = fixed + unfixed, []
            elif mask_related:
                masked_dispositions = []
                for entry in dispositions:
                    retry_id = entry.get("retryOrderId")
                    if "retryOrderId" in entry and (
                        not isinstance(retry_id, str) or retry_id not in visible_order_ids
                    ):
                        entry = {key: value for key, value in entry.items() if key != "retryOrderId"}
                    masked_dispositions.append(entry)
                dispositions = masked_dispositions
            row = {
                "pn": line.pn, "description": line.description, "qty": qty, "fixed": fixed, "unfixed": unfixed,
                "lineIndex": line.position, "dispositions": dispositions,
                "previouslyHandled": line.previously_handled,
            }
            if line.source_receipt_id in sources:
                receipt = sources[line.source_receipt_id]
                row.update(
                    sourceReceiptId=line.source_receipt_id, sourceHeadNo=line.source_head_no,
                    sourceVersion=receipt.version,
                )
            item["lines"].append(row)
        payload.append(item)
    return payload
