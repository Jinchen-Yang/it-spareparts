"""商城库房。每次先登记请求号、按 PN/档位顺序锁行，再在同一事务中更改实物、凭证与余额。"""

import hashlib
import json
from collections import defaultdict
from contextlib import contextmanager
from uuid import UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import PN, SKU, AuditLog, now_utc
from app.services.alias_guard import lock_writable_pns
from app.services.pn import normalize_pn
from app.services.warehouse import (
    Balance,
    CommandResult,
    History,
    Location,
    WarehouseError,
    _validate_serials,
)
from app.stock_guard import project_balance
from app.warehouse_models import (
    WarehouseBinding,
    WarehouseMovement,
    WarehousePosition,
    WarehouseReceipt,
    WarehouseReservation,
    WarehouseSku,
)

HOLD = "HOLD"
ORDER_ACTIONS = ("reserve", "ship", "release")


@contextmanager
def transaction(sessions):
    try:
        with sessions.begin() as db:
            db.execute(text("SET LOCAL lock_timeout='3s'"))
            yield db
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in {"55P03", "40P01", "40001", "57014"}:
            raise WarehouseError(503, "busy", "库存正被其他操作占用，请保留原单号重试") from None
        raise


def _check(ok, reason, code="inventory_inconsistent", status=409):
    if not ok:
        raise WarehouseError(status, code, reason)


def _valid(value: str, length: int):
    return value and value.isprintable() and len(value) <= length


def _bin(name: str):
    _check(_valid(name, 80), "请核对库位名称", "invalid_location", 422)
    return HOLD if name.upper() == HOLD else name


def _begin(db, request_id, actor, kind, data):
    """唯一键同时串行化重试和异参撞号。失败回滚时不占用单号。"""
    digest = hashlib.sha256(json.dumps([kind, actor, data], sort_keys=True).encode()).hexdigest()
    created = db.scalar(
        insert(WarehouseReceipt)
        .values(request_id=request_id, actor=actor, payload_hash=digest, created_at=now_utc())
        .on_conflict_do_nothing()
        .returning(WarehouseReceipt.request_id)
    )
    if not created:
        previous = db.get(WarehouseReceipt, request_id)
        _check(
            previous and previous.payload_hash == digest,
            "单号已用于其他操作，请核对原单",
            "request_conflict",
        )
    return not created


def _balance(summary: WarehouseSku, positions: list[WarehousePosition]):
    bins = {}
    for pos in positions:
        if not pos.quantity:
            continue
        row = bins.setdefault(
            pos.location, Location(location=pos.location, quantity=0, reserved=0, serials=[])
        )
        row.quantity += pos.quantity
        row.reserved += pos.reserved
        if pos.serial:
            row.serials.append(pos.serial)
    on_hand = sum(x.quantity for x in bins.values())
    reserved = sum(x.reserved for x in bins.values())
    _check(on_hand <= 2_000_000_000, "本档库存超过上限", "capacity_exceeded")
    return Balance(
        sku_id=summary.sku_id,
        version=summary.version,
        tracked=summary.tracked,
        on_hand=on_hand,
        reserved=reserved,
        available=on_hand - reserved - (bins[HOLD].quantity if HOLD in bins else 0),
        locations=[bins[k] for k in sorted(bins)],
    )


def _checked_balance(summary, positions):
    row = _balance(summary, positions)
    _check(
        (row.on_hand, row.available, row.reserved)
        == (summary.on_hand, summary.available, summary.reserved),
        "库位与库存余额不一致，请核账",
    )
    return row


def balances(db: Session, ids: list[UUID]) -> dict[UUID, Balance]:
    """单条 SQL 读取同一提交快照的库位、占用和版本，无需给读请求加写锁。"""
    if not ids:
        return {}
    summaries = {}
    positions = defaultdict(list)
    for summary, pos in db.execute(
        select(WarehouseSku, WarehousePosition)
        .join(SKU, SKU.id == WarehouseSku.sku_id)
        .join(WarehouseBinding, WarehouseBinding.pn_id == SKU.pn_id)
        .outerjoin(
            WarehousePosition,
            (WarehousePosition.sku_id == WarehouseSku.sku_id) & (WarehousePosition.quantity > 0),
        )
        .where(
            WarehouseSku.sku_id.in_(ids),
            WarehouseBinding.local_stock.is_(True),
            WarehouseBinding.completed.is_(True),
        )
        .order_by(WarehouseSku.sku_id, WarehousePosition.id)
        .execution_options(populate_existing=True)
    ):
        summaries[summary.sku_id] = summary
        if pos is not None:
            positions[summary.sku_id].append(pos)
    return {key: _checked_balance(summary, positions[key]) for key, summary in summaries.items()}


def history(db: Session, sku_id: UUID) -> History:
    records = db.execute(
        select(WarehouseMovement, WarehouseReceipt)
        .join(WarehouseReceipt, WarehouseReceipt.request_id == WarehouseMovement.request_id)
        .where(WarehouseMovement.sku_id == sku_id)
        .order_by(WarehouseMovement.id.desc())
        .limit(50)
    )
    return History(
        items=[
            dict(
                movement_id=str(m.id),
                request_id=m.request_id,
                sku_id=sku_id,
                actor=r.actor,
                created_at=r.created_at,
                **m.details,
            )
            for m, r in records
        ]
    )


def _pair(db, pn_id):
    pair = {
        s.grade: s
        for s in db.scalars(
            select(SKU)
            .where(SKU.pn_id == pn_id)
            .order_by(SKU.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    _check(set(pair) == {"good", "bad"}, "请先核对 PN 的好坏两档")
    return pair


def _check_binding(binding):
    _check(binding and binding.completed, "请先完成 PN 期初核对", "not_bound")
    _check(
        binding.local_stock, "原独立仓已管理该 PN，请先核对实物、占用与历史流水", "external_binding"
    )


def _bind_locked(db, pn_id, pair, request_id, user_id, tracked, opening):
    actual = {s.id: s.qty_on_hand for s in pair.values() if s.qty_on_hand}
    _check(
        len(opening) == len(actual) and {x.sku_id: x.quantity for x in opening} == actual,
        "期初件数与当前库存不符，请刷新核对两档数量",
        "opening_mismatch",
    )
    digest = hashlib.sha256(
        json.dumps([tracked, [x.model_dump(mode="json") for x in opening]], sort_keys=True).encode()
    ).hexdigest()
    key = db.scalar(
        insert(WarehouseBinding)
        .values(
            pn_id=pn_id,
            request_id=request_id,
            created_by=user_id,
            payload_hash=digest,
            completed=True,
            local_stock=True,
            tracked=tracked,
            created_at=now_utc(),
        )
        .on_conflict_do_nothing()
        .returning(WarehouseBinding.pn_id)
    )
    _check(key, "该 PN 已绑定或绑定单号已使用", "binding_conflict")
    seen = set()
    for sku in pair.values():
        item = next((x for x in opening if x.sku_id == sku.id), None)
        location = _bin(item.location) if item else ""
        db.add(
            WarehouseSku(
                sku_id=sku.id,
                tracked=tracked,
                version=1 if item else 0,
                on_hand=sku.qty_on_hand,
                available=0 if location == HOLD else sku.qty_on_hand,
                reserved=0,
                updated_at=now_utc(),
            )
        )
    db.flush()
    for item in opening:
        _validate_serials(tracked, item.quantity, item.serials)
        _check(
            not seen.intersection(item.serials), "好坏两档序列号不能重复", "duplicate_serial", 422
        )
        seen.update(item.serials)
        location = _bin(item.location)
        for serial in item.serials or [None]:
            db.add(
                WarehousePosition(
                    pn_id=pn_id,
                    sku_id=item.sku_id,
                    serial=serial,
                    location=location,
                    quantity=1 if tracked else item.quantity,
                    reserved=0,
                )
            )
        db.add(
            WarehouseMovement(
                request_id=request_id,
                sku_id=item.sku_id,
                details=dict(
                    action="receive",
                    quantity=item.quantity,
                    before=0,
                    after=item.quantity,
                    location=location,
                    destination="",
                    notes="期初入库",
                    serials=item.serials,
                ),
            )
        )
    db.add(
        AuditLog(
            actor_id=user_id,
            action="warehouse_bind",
            entity="pn",
            entity_id=pn_id,
            detail={
                "request_id": str(request_id),
                "tracked": tracked,
                "opening": {str(k): n for k, n in actual.items()},
            },
        )
    )
    db.flush()


def bind(db, user_id, data):
    replay = _begin(db, data.request_id, str(user_id), "bind", data.model_dump(mode="json"))
    lock_writable_pns(db, [data.pn_id])
    pair = _pair(db, data.pn_id)
    if not replay:
        _bind_locked(db, data.pn_id, pair, data.request_id, user_id, data.tracked, data.opening)
    result = balances(db, [s.id for s in pair.values()])
    _check(len(result) == 2, "该 PN 的库房绑定不完整")
    return list(result.values())


class _Ledger:
    """持有 PN 与双档 SKU 锁，库位行可跨档移动，已出库的 SN 保留原档归还依据。"""

    def __init__(self, db, pn_id, pair, request_id):
        self.db = db
        self.pn_id = pn_id
        self.request_id = request_id
        self.skus = {s.id: s for s in pair.values()}
        binding = db.get(WarehouseBinding, pn_id)
        _check_binding(binding)
        self.tracked = binding.tracked
        self.summaries = {
            row.sku_id: row
            for row in db.scalars(
                select(WarehouseSku)
                .where(WarehouseSku.sku_id.in_(self.skus))
                .order_by(WarehouseSku.sku_id)
                .with_for_update()
            )
        }
        _check(self.summaries.keys() == self.skus.keys(), "请核对双档余额")
        self.positions = list(
            db.scalars(
                select(WarehousePosition)
                .where(
                    WarehousePosition.sku_id.in_(self.skus),
                    (WarehousePosition.quantity > 0) | (WarehousePosition.serial.is_(None)),
                )
                .order_by(WarehousePosition.id)
                .with_for_update()
            )
        )
        for key, row in self.summaries.items():
            _check(
                row.tracked == self.tracked and self.skus[key].qty_on_hand == row.on_hand,
                "实物与商城余额不一致，请核账",
            )
            _checked_balance(row, self.rows(key))

    def rows(self, key):
        return [p for p in self.positions if p.sku_id == key and p.quantity]

    def receive(self, key, location, quantity, serials):
        known = {p.serial: p for p in self.positions if p.serial is not None}
        if serials:
            known.update(
                {
                    p.serial: p
                    for p in self.db.scalars(
                        select(WarehousePosition)
                        .where(
                            WarehousePosition.pn_id == self.pn_id,
                            WarehousePosition.serial.in_(serials),
                            WarehousePosition.quantity == 0,
                        )
                        .order_by(WarehousePosition.id)
                        .with_for_update()
                    )
                }
            )
        for serial in serials or [None]:
            if serial:
                row = known.get(serial)
                if row:
                    _check(not row.quantity, "序列号已入库，请核对好坏两档", "duplicate_serial")
                    _check(
                        row.sku_id == key and location == HOLD,
                        "已出库序列号须按原档退至 HOLD 待检库位",
                        "return_to_hold",
                    )
                    row.location = HOLD
                    if row not in self.positions:
                        self.positions.append(row)
            else:
                row = next(
                    (p for p in self.positions if p.sku_id == key and p.location == location), None
                )
            if not row:
                row = WarehousePosition(
                    pn_id=self.pn_id,
                    sku_id=key,
                    location=location,
                    quantity=0,
                    reserved=0,
                    serial=serial,
                )
                self.db.add(row)
                self.positions.append(row)
            row.quantity += 1 if serial else quantity

    def pick(self, key, quantity, location, serials):
        wanted = set(serials)
        picked = []
        for row in self.rows(key):
            if location and row.location != location:
                continue
            if not location and row.location == HOLD:
                continue
            if wanted and row.serial not in wanted:
                continue
            take = min(row.quantity - row.reserved, quantity)
            if take:
                picked.append((row, take))
                quantity -= take
            if not quantity:
                break
        _check(not quantity, "可用库存不足，请核对库位、数量和占用", "insufficient_stock")
        return picked

    def order(self, key, action, quantity, reservation_id):
        reason = "订单占用已存在、已处理或件数不符"
        if action == "reserve":
            picked = self.pick(key, quantity, "", [])
            new = self.db.scalar(
                insert(WarehouseReservation)
                .values(
                    id=reservation_id,
                    sku_id=key,
                    quantity=quantity,
                    state="reserved",
                    allocation={str(p.id): n for p, n in picked},
                )
                .on_conflict_do_nothing()
                .returning(WarehouseReservation.id)
            )
            _check(new, reason, "reservation_conflict")
            for row, n in picked:
                row.reserved += n
        else:
            hold = self.db.get(WarehouseReservation, reservation_id, with_for_update=True)
            _check(
                hold
                and hold.state == "reserved"
                and hold.sku_id == key
                and hold.quantity == quantity,
                reason,
                "reservation_conflict",
            )
            positions = {str(p.id): p for p in self.rows(key)}
            _check(
                sum(hold.allocation.values()) == quantity
                and hold.allocation.keys() <= positions.keys(),
                "订单与占用实物不符",
            )
            picked = [(positions[i], n) for i, n in hold.allocation.items()]
            for row, n in picked:
                _check(0 < n <= row.reserved, "订单占用已变化")
                row.reserved -= n
                if action == "ship":
                    row.quantity -= n
            hold.state = "shipped" if action == "ship" else "released"
        return [p.serial for p, _ in picked if p.serial]

    def record(self, key, details):
        summary = self.summaries[key]
        before = summary.on_hand
        summary.version += 1
        summary.updated_at = now_utc()
        row = _balance(summary, self.rows(key))
        summary.on_hand, summary.reserved, summary.available = (
            row.on_hand,
            row.reserved,
            row.available,
        )
        self.db.add(
            WarehouseMovement(
                request_id=self.request_id,
                sku_id=key,
                details=dict(details, before=before, after=row.on_hand),
            )
        )
        self.db.flush()
        project_balance(self.db, self.skus[key], row.on_hand)
        return row

    def post(
        self, key, action, quantity, location, serials, notes, destination="", reservation_id=""
    ):
        _check(
            type(quantity) is int and (0 if action == "count" else 1) <= quantity <= 399960,
            "件数须为范围内的整数",
            "invalid_quantity",
            422,
        )
        other = next(k for k in self.skus if k != key)
        if action in ORDER_ACTIONS:
            _check(
                _valid(reservation_id, 160) and not (location or serials or destination),
                "请核对订单占用参数",
                "invalid_order",
                422,
            )
            serials = self.order(key, action, quantity, reservation_id)
        else:
            location = _bin(location)
            _validate_serials(self.tracked, quantity, serials)
            if action == "receive":
                self.receive(key, location, quantity, serials)
            elif action == "count":
                stock = [p for p in self.rows(key) if p.location == location]
                if self.tracked:
                    _check(
                        set(serials) == {p.serial for p in stock},
                        "盘点序列号不符，请逐件核查",
                        "serial_mismatch",
                    )
                elif stock:
                    _check(stock[0].reserved <= quantity, "盘点数低于占用数", "insufficient_stock")
                    stock[0].quantity = quantity
                elif quantity:
                    self.receive(key, location, quantity, [])
            else:
                _check(
                    action in ("issue", "transfer", "regrade"),
                    "未知库存操作",
                    "invalid_action",
                    422,
                )
                _check(
                    action != "issue" or location != HOLD,
                    "待检件不可出库，请验收后移库",
                    "invalid_location",
                    422,
                )
                if action == "transfer":
                    destination = _bin(destination)
                    _check(destination != location, "目标库位与原库位相同", "invalid_location", 422)
                for row, n in self.pick(key, quantity, location, serials):
                    if action == "issue":
                        row.quantity -= n
                    elif row.serial:
                        if action == "transfer":
                            row.location = destination
                        else:
                            row.sku_id = other
                    else:
                        row.quantity -= n
                        self.receive(
                            other if action == "regrade" else key, destination or location, n, []
                        )
        details = dict(
            action=action,
            location=location,
            destination=destination,
            quantity=quantity,
            serials=serials,
            notes=notes,
            reservation_id=reservation_id or None,
        )
        result = [self.record(key, details)]
        if action == "regrade":
            result.append(self.record(other, dict(details, from_sku_id=str(key))))
        return result


def command(db, payload):
    request_id = UUID(payload["request_id"])
    sku_id = UUID(payload["sku_id"])
    action = payload["action"]
    replay = _begin(db, request_id, payload["actor"], "command", payload)
    pn_id = db.scalar(select(SKU.pn_id).where(SKU.id == sku_id))
    _check(pn_id, "请核对商品规格", "not_bound")
    try:
        lock_writable_pns(db, [pn_id])
    except HTTPException:
        raise WarehouseError(409, "inactive", "商品已停用或正在合并") from None
    pair = _pair(db, pn_id)
    ledger = _Ledger(db, pn_id, pair, request_id)
    _check(sku_id in ledger.summaries, "该 SKU 已移出当前 PN")
    if replay:
        keys = list(ledger.summaries) if action == "regrade" else [sku_id]
        result = list(balances(db, keys).values())
    else:
        _check(
            ledger.summaries[sku_id].version == payload["expected_version"],
            "库存已变更，请刷新后重试",
            "stale_version",
        )
        result = ledger.post(
            sku_id,
            action,
            payload["quantity"],
            payload["location"],
            payload["serials"],
            payload["notes"],
            payload["destination"],
            payload["reservation_id"],
        )
    return CommandResult(request_id=request_id, replayed=replay, balances=result)


def receive_handoff(db, user_id, event_id, handoff_id, data, *, replayed, pn_id):
    """交接事件即库房入库单号。复核商城私有的档位与 SN，不向交接表写入 SN。"""
    payload = dict(handoff_id=str(handoff_id), **data.model_dump(mode="json"))
    existing = _begin(db, event_id, str(user_id), "return_handoff", payload)
    _check(existing == replayed, "交接记录与库房回执不一致，请核对原单")
    if existing:
        return
    lock_writable_pns(db, [pn_id])
    pair = _pair(db, pn_id)
    ledger = _Ledger(db, pn_id, pair, event_id)
    key = pair[data.grade].id
    ledger.post(key, "receive", data.quantity, HOLD, data.serials, f"维保返件交接单 {handoff_id}")


def receive(db, user_id, data):
    replay = _begin(db, data.request_id, str(user_id), "receipts", data.model_dump(mode="json"))
    result = dict(
        request_id=data.request_id,
        replayed=replay,
        lines=len(data.lines),
        quantity=sum(line.quantity for line in data.lines),
    )
    if replay:
        return result
    names = [normalize_pn(line.pn) for line in data.lines]
    keys = dict(db.execute(select(PN.pn_norm, PN.id).where(PN.pn_norm.in_(names))).all())
    for i, name in enumerate(names, 1):
        _check(name in keys, f"第 {i} 行找不到主 PN，请先建立商品资料", "not_found", 422)
    locked = lock_writable_pns(db, keys.values())
    _check(keys == {pn.pn_norm: pn.id for pn in locked}, "PN 已变更，请刷新后重试")
    ledgers = {}
    for i, (name, line) in enumerate(zip(names, data.lines, strict=True), 1):
        pn_id = keys[name]
        try:
            if pn_id not in ledgers:
                pair = _pair(db, pn_id)
                if db.get(WarehouseBinding, pn_id) is None:
                    _check(
                        not any(s.qty_on_hand for s in pair.values()),
                        "该 PN 有历史库存，请先核对两档期初",
                        "opening_required",
                    )
                    _bind_locked(
                        db,
                        pn_id,
                        pair,
                        uuid5(data.request_id, str(pn_id)),
                        user_id,
                        bool(line.serials),
                        [],
                    )
                ledgers[pn_id] = _Ledger(db, pn_id, pair, data.request_id)
            ledger = ledgers[pn_id]
            key = next(k for k, s in ledger.skus.items() if s.grade == line.grade)
            ledger.post(key, "receive", line.quantity, line.location, line.serials, data.notes)
        except WarehouseError as e:
            raise WarehouseError(e.status_code, e.code, f"第 {i} 行：{e.detail}") from None
    return result
