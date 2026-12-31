"""维修任务单：责任流转、送修来源与结果数量。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.business_time import BUSINESS_TZ
from app.models.maintenance_repair_orders import (
    MaintenanceRepairOrder as Order,
    MaintenanceRepairOrderLine as Line,
    repair_order_no_sequence,
)
from app.models.system import SysUser
from app.schemas.inspection_repair import (
    AssignAction,
    ClaimAction,
    CreateLine,
    CreateRepairOrder,
    DispatchAction,
    DispositionCorrection,
    DisposeAction,
    EditAction,
    RepairOrderAction,
    RepairRole,
    ResultAction,
    ReturnAction,
)
from app.services.repair_order_dispatch import (
    NEW_ROUTES,
    _RETRY_EVENT_PREFIX,
    _RETRY_NOTE_PREFIX,
    _append_event,
    _can_see,
    _event,
    _in_pool,
    _pending,
    _unfinished,
    account_context,
    active_user_query as active_user_query,
    authorized_person as _authorized_person,
    dispatch_order,
    handler_roles,
    handoff,
    initial_recipient,
    recheck_actor as recheck_actor,
    require_assignee,
    retry_recipient,
    return_to_dispatch,
    roles_for as roles_for,
    session_payload as session_payload,
)
from app.services.repair_order_views import (
    list_orders as list_orders,
    order_payloads as order_payloads,
    replay_payload as replay_payload,
)


def _new_order(
    db: Session,
    account: SysUser,
    *,
    creator_id: int,
    mode: str,
    note: str,
    lines: list[Line],
    at: datetime,
    recipient: SysUser | None,
    parent: Line | None = None,
) -> Order:
    serial = db.scalar(select(repair_order_no_sequence.next_value()))
    order = Order(
        id=f"WX-{at:%Y%m%d}-{serial:03d}", creator_id=creator_id,
        mode=mode, route="managed" if mode == "internal" else "external",
        returned=False, note=note, version=1, created_at=at,
        history=[_event(account, f"{_RETRY_EVENT_PREFIX}{parent.order_id}" if parent else "创建维修单", at)],
        repair_source_line_id=parent.id if parent else None, lines=lines,
    )
    if recipient is not None:
        handoff(order, account, recipient, at, to_manager=mode == "internal")
    else:
        _append_event(order, account, "原责任人不可用，等待建单人或维修主管补派", at)
    db.add(order)
    return order


def _new_line(position: int, *, pn: str, description: str, qty: int) -> Line:
    return Line(
        position=position, pn=pn, description=description, qty=qty, source_reserved_qty=0,
        fixed=0, unfixed=0, previously_handled=False, dispositions=[],
    )


def _sources_for_write(
    db: Session, account: SysUser, role: RepairRole, expected: dict[str, int | None],
    quantities: dict[str, int], existing: dict[str, int], *, check_ids: set[str] | None = None,
) -> dict[str, dict]:
    if not (quantities or existing):
        return {}
    if role != "supervisor":
        raise HTTPException(403, "只有维修主管可选择维保返还来源")
    from app.services.repair_order_sources import reserve_return_sources

    return reserve_return_sources(db, account_context(account), expected, quantities, existing, check_ids=check_ids)


def _creation_sources(specs: list[CreateLine]) -> tuple[dict[str, int], dict[str, int]]:
    expected: dict[str, int] = {}
    quantities: Counter[str] = Counter()
    for spec in specs:
        receipt_id, version = spec.sourceReceiptId, spec.sourceVersion
        if receipt_id is None:
            if version is not None:
                raise HTTPException(422, "返还来源与版本必须同时提交")
            continue
        if version is None:
            raise HTTPException(422, "请刷新返还来源后重试")
        if expected.setdefault(receipt_id, version) != version:
            raise HTTPException(422, "同一返还来源不能使用不同版本")
        quantities[receipt_id] += spec.qty
    return expected, dict(quantities)


def create_order(db: Session, account: SysUser, role: RepairRole, body: CreateRepairOrder) -> Order:
    if role not in {"sales", "supervisor"}:
        raise HTTPException(403, "只有销售与维修主管可新建维修单")
    recipient = initial_recipient(db, body)
    versions, quantities = _creation_sources(body.lines)
    sources = _sources_for_write(db, account, role, versions, quantities, {})
    lines = []
    for position, spec in enumerate(body.lines):
        source = sources.get(spec.sourceReceiptId)
        line = _new_line(
            position, pn=source["pn"] if source else spec.pn,
            description=(source["description"] or "") if source else spec.description, qty=spec.qty,
        )
        if source:
            line.source_receipt_id = spec.sourceReceiptId
            line.source_version = source["version"]
            line.source_head_no = source["headNo"]
        lines.append(line)
    return _new_order(
        db, account, creator_id=account.id, mode=body.mode, note=body.note, lines=lines,
        recipient=recipient, at=datetime.now(BUSINESS_TZ),
    )


def _check_quantities(qty: int, fixed: int, unfixed: int, dispositions: list[dict]) -> None:
    if fixed + unfixed > qty:
        raise HTTPException(409, "修好与没修好数量合计不能超过该条维修数量")
    totals = Counter()
    for entry in dispositions:
        totals[entry["result"]] += entry["qty"]
    if totals["fixed"] > fixed or totals["unfixed"] > unfixed:
        raise HTTPException(409, "已登记去向超出对应结果，请同时更正去向数量")


def _correct_dispositions(prior: list[dict], corrections: list[DispositionCorrection] | None) -> list[dict]:
    if corrections is None:
        return prior
    if len(corrections) != len(prior):
        raise HTTPException(422, "请保留原去向记录，可将主公司或电商数量更正为零")
    result = []
    for before, after in zip(prior, corrections, strict=True):
        if before["kind"] != after.kind or before["result"] != after.result:
            raise HTTPException(422, "请保留原去向与结果类别")
        if before["kind"] == "retry" and (
            before["qty"] != after.qty
            or ("retryOrderId" in after.model_fields_set and before.get("retryOrderId") != after.retryOrderId)
        ):
            raise HTTPException(422, "请保留原二次维修单的关联和数量")
        result.append({**before, "qty": after.qty})
    return result


def _edit_order(db: Session, order: Order, account: SysUser, body: EditAction, at: datetime) -> None:
    routed = order.route in NEW_ROUTES
    if routed and body.mode != order.mode:
        raise HTTPException(422, "维修单不能通过更正切换委内库和委外库")
    old_lines = list(order.lines)
    indices = body.sourceIndices
    if indices is None:
        indices = [i if i < len(old_lines) else None for i in range(len(body.lines))]
    original_indices = [i for i in indices if i is not None]
    if (
        len(indices) != len(body.lines) or len(set(original_indices)) != len(original_indices)
        or any(i >= len(old_lines) for i in original_indices)
    ):
        raise HTTPException(422, "任务条来源无效或重复")
    removed = set(range(len(old_lines))) - set(original_indices)
    if any(
        old_lines[i].previously_handled or old_lines[i].fixed or old_lines[i].unfixed or old_lines[i].dispositions
        for i in removed
    ):
        raise HTTPException(422, "已办理的任务条须保留，可更正数量")

    # 二次维修量已经从上一轮对应结果中扣除，保持父条与子单守恒。
    if order.repair_source_line_id and (
        indices != [0] or len(old_lines) != 1 or body.lines[0].qty != old_lines[0].qty
        or body.lines[0].pn != old_lines[0].pn
    ):
        raise HTTPException(422, "二次维修须保留原单关联的 PN 与件数")

    existing: Counter[str] = Counter()
    for line in old_lines:
        if line.source_receipt_id:
            existing[line.source_receipt_id] += line.qty
    quantities: Counter[str] = Counter()
    expected: dict[str, int | None] = {}
    increases: set[str] = set()
    lines = []
    for position, (spec, old_index) in enumerate(zip(body.lines, indices, strict=True)):
        old = old_lines[old_index] if old_index is not None else None
        receipt_id = old.source_receipt_id if old is not None else None
        if "sourceReceiptId" in spec.model_fields_set and spec.sourceReceiptId != receipt_id:
            raise HTTPException(422, "更正任务条时须保留原返还来源")
        if not receipt_id and spec.sourceVersion is not None:
            raise HTTPException(422, "缺少对应的返还来源")
        if receipt_id:
            if spec.pn != old.pn:
                raise HTTPException(422, "来源任务条的 PN 须与原返还一致")
            quantities[receipt_id] += spec.qty
            if spec.qty > old.qty:
                increases.add(receipt_id)
            if spec.sourceVersion is not None:
                if expected.setdefault(receipt_id, spec.sourceVersion) != spec.sourceVersion:
                    raise HTTPException(422, "同一返还来源不能使用不同版本")
        if old and spec.pn != old.pn and any(entry["kind"] == "retry" for entry in old.dispositions):
            raise HTTPException(422, "已送二次维修的任务条须保留关联 PN")
        if routed and (spec.fixed or spec.unfixed) and not (
            old and (old.previously_handled or old.fixed or old.unfixed)
        ):
            raise HTTPException(422, "该条还没有维修结果，请由当前承办人首次登记")
        dispositions = _correct_dispositions(old.dispositions if old else [], spec.dispositions)
        _check_quantities(spec.qty, spec.fixed, spec.unfixed, dispositions)
        lines.append((position, spec, old, dispositions))

    # 同一返还行可被多条任务引用。逐条识别上调，不能以另一条下调抵消选件校验。
    changed = {key for key in existing if key in increases or existing[key] != quantities[key]}
    checked = _sources_for_write(
        db, account, "supervisor", {key: expected[key] for key in changed if key in expected},
        {key: quantities[key] for key in changed if quantities[key]},
        {key: existing[key] for key in changed if existing[key]},
        check_ids=increases,
    )
    for _, spec, old, _ in lines:
        if old and old.source_receipt_id in checked and checked[old.source_receipt_id]["pn"] != spec.pn:
            raise HTTPException(409, "原返还明细的 PN 已变化，请另建维修单")
    was_pool = _in_pool(order)
    former_assignee = db.get(SysUser, order.assignee_id) if order.assignee_id else None
    former_name = former_assignee.username if former_assignee else None
    requested_name = body.assignee
    # 历史单通过更正接续时，交接前后都必须有待处理的余量。
    if routed or not _unfinished(order) or all(line.fixed + line.unfixed == line.qty for line in body.lines):
        if "assignee" in body.model_fields_set and requested_name != former_name:
            if not routed:
                raise HTTPException(409, "已登记全部结果，不能再派工")
            raise HTTPException(422, "更正不能改变承办人，请通过派工或改派办理")
        requested_name = former_name
    assignee = None
    if requested_name:
        assignee = (
            former_assignee if requested_name == former_name and body.mode == order.mode
            else _authorized_person(db, requested_name, handler_roles(body.mode))
        )
    old_assignee_id = order.assignee_id
    if body.creator is not None:
        former_creator = db.get(SysUser, order.creator_id)
        if former_creator.username != body.creator:
            order.creator_id = _authorized_person(db, body.creator, {"sales", "supervisor"}).id
    updated = []
    for position, spec, old, dispositions in lines:
        line = old if old else _new_line(position, pn=spec.pn, description=spec.description, qty=spec.qty)
        line.previously_handled = bool(line.previously_handled or line.fixed or line.unfixed or spec.fixed or spec.unfixed)
        line.position, line.pn, line.description = position, spec.pn, spec.description
        # 送修量与已占用的实物分开。历史释放后不得因再次调大或换行而重占。
        line.source_reserved_qty = min(line.source_reserved_qty, spec.qty)
        line.qty, line.fixed, line.unfixed = spec.qty, spec.fixed, spec.unfixed
        line.dispositions = dispositions
        updated.append(line)
    order.lines = updated
    order.note, order.mode = body.note, body.mode
    order.assignee_id = assignee.id if assignee else None
    if not routed:
        order.returned = not assignee and (not was_pool or any(line.fixed or line.unfixed for line in updated))
    _append_event(order, account, "更正维修单", at)
    if old_assignee_id != order.assignee_id:
        if assignee:
            order.route = "assigned" if order.route == "pool" else order.route
            handoff(order, account, assignee, at)
        else:
            _append_event(order, account, "接回维修任务", at)


def apply_action(db: Session, account: SysUser, role: RepairRole, order_id: str, body: RepairOrderAction) -> Order:
    order = db.scalar(
        select(Order).where(Order.id == order_id).options(selectinload(Order.lines)).with_for_update()
    )
    if order is None:
        raise HTTPException(404, "维修单不存在或不在可见范围内")
    if not _can_see(order, account, role):
        # 领取后从对其他维修人员可见的公共池消失。仅已公开过的单可返回领取竞争。
        if isinstance(body, ClaimAction) and role == "technician" and order.route == "claimed":
            raise HTTPException(409, "任务已离开公共池")
        raise HTTPException(404, "维修单不存在或不在可见范围内")
    if order.version != body.version:
        raise HTTPException(409, "维修单已变化，请刷新后重试")
    at = datetime.now(BUSINESS_TZ)
    if isinstance(body, EditAction):
        if role != "supervisor":
            raise HTTPException(403, "只有维修主管可更正维修单")
        _edit_order(db, order, account, body, at)
    elif isinstance(body, ClaimAction):
        if role != "technician":
            raise HTTPException(403, "只有维修人员可以领取任务")
        if not _in_pool(order):
            raise HTTPException(409, "任务已离开公共池")
        order.assignee_id, order.route = account.id, "claimed"
        _append_event(order, account, "从公共池领取", at)
    elif isinstance(body, (AssignAction, DispatchAction)):
        dispatch_order(db, order, account, role, body, at)
    elif isinstance(body, ReturnAction):
        return_to_dispatch(order, account, role, at)
    elif isinstance(body, ResultAction):
        require_assignee(order, account, role)
        if not (body.fixed or body.unfixed):
            raise HTTPException(422, "请至少登记一件维修结果")
        line = _get_line(order, body.line)
        new_fixed, new_unfixed = line.fixed + body.fixed, line.unfixed + body.unfixed
        _check_quantities(line.qty, new_fixed, new_unfixed, line.dispositions)
        line.fixed, line.unfixed, line.previously_handled = new_fixed, new_unfixed, True
        _append_event(
            order, account, f"登记第 {body.line + 1} 条结果，修好 {body.fixed} 件，没修好 {body.unfixed} 件",
            at, kind="result",
        )
    elif isinstance(body, DisposeAction):
        if role != "admin":
            raise HTTPException(403, "只有去向管理员可以登记去向")
        _set_disposition(db, order, account, body, at)
    order.version += 1
    return order


def _get_line(order: Order, index: int) -> Line:
    if index >= len(order.lines):
        raise HTTPException(404, "维修任务条不存在")
    return order.lines[index]


def _set_disposition(db: Session, order: Order, account: SysUser, body: DisposeAction, at: datetime) -> None:
    line = _get_line(order, body.line)
    if body.qty > _pending(line, body.result):
        raise HTTPException(409, "去向数量超过该结果剩余待分配的数量")
    entry: dict[str, Any] = {"kind": body.kind, "result": body.result, "qty": body.qty}
    if body.kind == "retry":
        if body.result != "unfixed":
            raise HTTPException(422, "只有没修好的备件可以进入二次维修")
        retry = _new_order(
            db, account, creator_id=order.creator_id, mode=order.mode, at=at,
            note=f"{_RETRY_NOTE_PREFIX}{order.id}",
            lines=[_new_line(0, pn=line.pn, description=line.description, qty=body.qty)],
            parent=line, recipient=retry_recipient(db, order),
        )
        entry["retryOrderId"] = retry.id
    line.dispositions = [*line.dispositions, entry]
    _append_event(order, account, f"第 {body.line + 1} 条登记去向 {body.qty} 件", at, kind="disposition")
