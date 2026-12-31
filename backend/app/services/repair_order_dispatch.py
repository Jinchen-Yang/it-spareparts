"""D-0089 维修岗位、委内总管、委外跟进及历史任务交接规则。"""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import permissions
from app.models.maintenance_repair_orders import MaintenanceRepairOrder as Order, MaintenanceRepairOrderLine as Line
from app.models.system import SysUser
from app.schemas.inspection_repair import AssignAction, CreateRepairOrder, DispatchAction, RepairRole
from app.security import UserContext
from app.services.itsp_staff import active_itsp_staff, eligible_after_lock

ROLE_PAGES: dict[RepairRole, str] = {
    "supervisor": "page_repair_order_supervisor",
    "sales": "page_repair_order_sales",
    "technician": "page_repair_order_technician",
    "manager": "page_repair_order_manager",
    "tracker": "page_repair_order_tracker",
    "admin": "page_repair_order_disposition",
}
_RETRY_NOTE_PREFIX = "二次维修 · 来源维修单 "
_RETRY_EVENT_PREFIX = "登记二次维修，来源单 "
NEW_ROUTES = {"managed", "external"}
TRACKERS: set[RepairRole] = {"tracker", "technician"}


def handler_roles(mode: str) -> set[RepairRole]:
    # 历史单使用旧来源代码（assigned 等），库别和可接办岗位始终以 mode 为准。
    return TRACKERS if mode == "external" else {"technician"}


def roles_for(account: SysUser) -> list[RepairRole]:
    graph = permissions.effective_for_user(account)
    return [role for role, key in ROLE_PAGES.items() if graph.get(key, False)]


def account_context(account: SysUser) -> UserContext:
    return UserContext(
        user_id=account.username,
        role=account.role,
        salesperson_name=account.salesperson_name,
        permissions=permissions.effective_for_user(account),
        is_authenticated=True,
    )


def active_user_query():
    return select(SysUser).where(active_itsp_staff(), SysUser.deleted_at.is_(None))


def display_name(account: SysUser) -> str:
    return account.display_name or account.username


def session_payload(db: Session, account: SysUser) -> dict:
    roles = roles_for(account)
    if not roles:
        raise HTTPException(403, "无权访问检测与维修")
    technicians, trackers, managers = [], [], []
    can_dispatch = bool({"sales", "supervisor"}.intersection(roles))
    if can_dispatch or "manager" in roles:
        users = db.scalars(active_user_query().order_by(SysUser.display_name, SysUser.username))
        for user in users:
            candidate = {"username": user.username, "displayName": display_name(user)}
            capabilities = roles_for(user)
            if "technician" in capabilities:
                technicians.append(candidate)
            if can_dispatch:
                if "manager" in capabilities:
                    managers.append(candidate)
                if not TRACKERS.isdisjoint(capabilities):
                    trackers.append(candidate)
    return {
        "username": account.username, "displayName": display_name(account), "roles": roles,
        "technicians": technicians, "managers": managers, "trackers": trackers,
    }


def _eligible_person(db: Session, criterion, needed: set[RepairRole]) -> SysUser | None:
    user = db.scalar(
        active_user_query().where(criterion).with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if user is None or not eligible_after_lock(db, user) or needed.isdisjoint(roles_for(user)):
        return None
    return user


def recheck_actor(db: Session, account: SysUser, role: RepairRole) -> None:
    # 等幂等锁期间岗位或主站资格可能变化，锁定当前操作者直到本次写入提交。
    if _eligible_person(db, SysUser.id == account.id, {role}) is None:
        raise HTTPException(403, "当前维修岗位已变化，请刷新后重试")


def authorized_person(db: Session, username: str, needed: set[RepairRole]) -> SysUser:
    user = _eligible_person(db, SysUser.username == username, needed)
    if user is None:
        raise HTTPException(422, "请选择具备相应维修权限的实名账号")
    return user


def initial_recipient(db: Session, body: CreateRepairOrder) -> SysUser:
    if body.mode == "internal":
        if not body.manager or body.assignee:
            raise HTTPException(422, "委内维修须先交给委内总管，再由总管分配工程师")
        return authorized_person(db, body.manager, {"manager"})
    if not body.assignee or body.manager:
        raise HTTPException(422, "委外维修请直接选择委外跟进人")
    return authorized_person(db, body.assignee, TRACKERS)


def retry_recipient(db: Session, order: Order) -> SysUser | None:
    internal = order.mode == "internal"
    recipient_id = order.manager_id if internal else order.assignee_id
    if recipient_id is None:
        return None
    return _eligible_person(db, SysUser.id == recipient_id, {"manager"} if internal else TRACKERS)


def _pending(line: Line, result: str) -> int:
    count = line.fixed if result == "fixed" else line.unfixed
    return count - sum(entry["qty"] for entry in line.dispositions if entry["result"] == result)


def _has_pending(line: Line) -> bool:
    return _pending(line, "fixed") > 0 or _pending(line, "unfixed") > 0


def _unfinished(order: Order) -> bool:
    return any(line.fixed + line.unfixed < line.qty for line in order.lines)


def _in_pool(order: Order) -> bool:
    return (
        order.route == "pool" and not order.returned and order.assignee_id is None
        and all(not (line.fixed or line.unfixed) for line in order.lines)
    )


def _can_see(order: Order, account: SysUser, role: RepairRole) -> bool:
    if role == "supervisor":
        return True
    if role == "sales":
        return order.creator_id == account.id
    if role == "technician":
        return _in_pool(order) or order.assignee_id == account.id
    if role == "manager":
        return order.route == "managed" and order.manager_id == account.id
    if role == "tracker":
        return order.mode == "external" and order.assignee_id == account.id
    return role == "admin" and any(_has_pending(line) for line in order.lines)


def stage(order: Order, staff: dict[int, list[RepairRole]]) -> str:
    """按当前有效岗位分流待办，保存的交接记录与单据版本不随人员状态变化。"""
    if not _unfinished(order):
        return "pending_disposition" if any(_has_pending(line) for line in order.lines) else "completed"
    if order.assignee_id is not None and not handler_roles(order.mode).isdisjoint(staff.get(order.assignee_id, ())):
        return "in_progress"
    if order.route == "managed":
        if order.manager_id is None or "manager" not in staff.get(order.manager_id, ()):
            return "needs_dispatch"
        return "returned" if order.returned else "awaiting_engineer"
    if order.route == "external":
        return "returned" if order.returned else "needs_dispatch"
    if order.assignee_id is not None:
        return "needs_dispatch"
    return "pool" if _in_pool(order) else "returned"


def _event(account: SysUser, event: str, at: datetime, *, kind: str = "handoff") -> dict:
    return {
        "username": account.username, "name": display_name(account),
        "event": event, "at": at.isoformat(), "kind": kind,
    }


def _append_event(order: Order, account: SysUser, event: str, at: datetime, *, kind: str = "handoff") -> None:
    order.history = [*order.history, _event(account, event, at, kind=kind)]


def handoff(
    order: Order, actor: SysUser, recipient: SysUser, at: datetime, *, to_manager: bool = False,
) -> None:
    order.returned = False
    if to_manager:
        order.manager_id, order.assignee_id = recipient.id, None
        destination, receipt = "委内总管", "接收委内待派任务"
    else:
        order.assignee_id = recipient.id
        destination, receipt = (
            ("委外跟进人", "接办委外跟进任务") if order.mode == "external" else ("维修工程师", "接办维修任务")
        )
    _append_event(order, actor, f"派给{destination}{display_name(recipient)}", at)
    _append_event(order, recipient, receipt, at)


def dispatch_order(
    db: Session, order: Order, account: SysUser, role: RepairRole, action: AssignAction | DispatchAction, at: datetime,
) -> None:
    initiator = role == "supervisor" or (role == "sales" and order.creator_id == account.id)
    if not _unfinished(order):
        raise HTTPException(409, "已登记全部结果，不能再派工")
    if isinstance(action, DispatchAction):
        if not initiator or order.route != "managed":
            raise HTTPException(403, "只有维修主管或本单建单人可以指定委内总管")
        manager = authorized_person(db, action.manager, {"manager"})
        if manager.id == order.manager_id:
            raise HTTPException(409, "该总管已负责此单")
        handoff(order, account, manager, at, to_manager=True)
        return

    if order.route == "managed":
        if role != "manager" or order.manager_id != account.id:
            raise HTTPException(403, "委内维修只能由本单委内总管分配工程师")
    elif order.route == "external":
        if not initiator:
            raise HTTPException(403, "只有维修主管或本单建单人可以指定委外跟进人")
    else:
        if role != "supervisor":
            raise HTTPException(403, "只有维修主管可以派发历史任务")
        if order.assignee_id is not None:
            raise HTTPException(409, "主管可派发待领或待接回的历史任务")
        if order.route == "pool":
            order.route = "assigned"
    recipient = authorized_person(db, action.assignee, handler_roles(order.mode))
    if recipient.id == order.assignee_id:
        raise HTTPException(409, "该人员已承接此单")
    handoff(order, account, recipient, at)


def require_assignee(order: Order, account: SysUser, role: RepairRole) -> None:
    if role not in handler_roles(order.mode) or order.assignee_id != account.id:
        raise HTTPException(403, "只有当前维修承接人可以办理任务")


def return_to_dispatch(order: Order, account: SysUser, role: RepairRole, at: datetime) -> None:
    require_assignee(order, account, role)
    if not _unfinished(order):
        raise HTTPException(409, "结果已登记完毕，无法退回")
    order.assignee_id, order.returned = None, True
    target = {"managed": "委内库，等待重新派工", "external": "建单人"}.get(order.route, "维修主管")
    _append_event(order, account, f"退回{target}", at)
