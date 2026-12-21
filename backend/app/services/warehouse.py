"""商城库房和原独立仓适配入口。严格校验权威库存，绝不以本地缓存代替可售数。"""

import hashlib
import json
import logging
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import PN, SKU, AuditLog, now_utc
from app.schema_base import StrictInput
from app.services.alias_guard import lock_writable_pns
from app.stock_guard import project_balance
from app.warehouse_models import WarehouseBinding, WarehouseOffer, WarehouseSku

logger = logging.getLogger(__name__)
Amount = Annotated[int, Field(ge=0, le=2_000_000_000, strict=True)]
Version = Annotated[int, Field(ge=0, strict=True)]
Serial = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class WarehouseError(Exception):
    def __init__(self, status_code: int, code: str, detail: str):
        self.status_code = status_code
        self.detail = detail
        self.code = code
        super().__init__(detail)


class Opening(StrictInput):
    sku_id: UUID
    location: Code
    quantity: int = Field(strict=True, ge=1, le=399960)
    serials: list[Serial] = Field(default_factory=list, max_length=500)


class Bind(StrictInput):
    pn_id: UUID
    request_id: UUID
    tracked: StrictBool
    opening: list[Opening] = Field(default_factory=list, max_length=2)


class Movement(Opening):
    request_id: UUID
    action: Literal["receive", "issue", "count", "transfer", "regrade"]
    quantity: int = Field(strict=True, ge=0, le=399960)
    expected_version: Version
    notes: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=300, pattern=r"^[^\x00]+$"
        ),
    ]
    destination: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""

    @model_validator(mode="after")
    def verify(self) -> Self:
        if self.quantity == 0 and self.action != "count":
            raise ValueError("仅盘点可以为零")
        if (self.action == "transfer") != bool(self.destination):
            raise ValueError("只有移库需要目标库位")
        if self.destination == self.location:
            raise ValueError("目标库位与原库位相同")
        return self


class ReceiptLine(StrictInput):
    pn: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=256, pattern=r"^[^\x00]+$"
        ),
    ]
    grade: Literal["good", "bad"]
    location: Code
    quantity: int = Field(strict=True, ge=1, le=399960)
    serials: list[Serial] = Field(default_factory=list, max_length=500)


class Receipt(StrictInput):
    request_id: UUID
    notes: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=300, pattern=r"^[^\x00]+$"
        ),
    ]
    lines: list[ReceiptLine] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def verify(self) -> Self:
        if sum(len(x.serials) for x in self.lines) > 2000:
            raise ValueError("每批序列号请控制在 2000 条以内")
        return self


class Location(BaseModel):
    location: Code
    quantity: Amount
    reserved: Amount
    serials: list[Serial]


class Balance(BaseModel):
    sku_id: UUID
    version: Version
    tracked: StrictBool
    on_hand: Amount
    available: Amount
    reserved: Amount
    locations: list[Location]

    @model_validator(mode="after")
    def verify(self) -> Self:
        if (
            sum(x.quantity for x in self.locations) != self.on_hand
            or sum(x.reserved for x in self.locations) != self.reserved
            or len({x.location for x in self.locations}) != len(self.locations)
            or any(x.quantity < x.reserved for x in self.locations)
            or any(len(x.serials) != (x.quantity if self.tracked else 0) for x in self.locations)
            or (
                self.tracked
                and len({sn for x in self.locations for sn in x.serials}) != self.on_hand
            )
            or self.available
            > sum(x.quantity - x.reserved for x in self.locations if x.location != "HOLD")
        ):
            raise ValueError("库存汇总不一致")
        return self


class Balances(BaseModel):
    balances: list[Balance]


class CommandResult(Balances):
    request_id: UUID
    replayed: StrictBool


class HistoryItem(BaseModel):
    movement_id: str | None = None
    request_id: UUID
    sku_id: UUID
    action: str
    location: str
    destination: str
    quantity: Amount
    actor: str
    notes: str
    created_at: datetime
    serials: list[str]
    reservation_id: str | None = None
    before: Amount | None = None
    after: Amount | None = None
    from_sku_id: UUID | None = None


class History(BaseModel):
    items: list[HistoryItem] = Field(max_length=50)


def require_enabled(settings: Settings) -> None:
    if not settings.inventree_enabled:
        raise WarehouseError(409, "disabled", "尚未启用库房管理")


def _invalid() -> WarehouseError:
    return WarehouseError(502, "invalid_response", "仓库回执无法核实，请按原单号核对")


def _token(settings: Settings) -> str:
    require_enabled(settings)
    if settings.inventree_backend != "external":
        raise WarehouseError(409, "wrong_backend", "当前库房未使用独立仓服务")
    token = settings.inventree_token.get_secret_value()
    if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
        raise WarehouseError(503, "not_configured", "库存服务未配置")
    return token


def _post[T: BaseModel](settings: Settings, path: str, data: dict, schema: type[T]) -> T:
    token = _token(settings)
    try:
        with httpx.Client(
            timeout=settings.inventree_timeout_seconds, trust_env=False, follow_redirects=False
        ) as client:
            response = client.post(
                f"{str(settings.inventree_url).rstrip('/')}/v1/{path}",
                headers={"Authorization": f"Bearer {token}"},
                json=data,
            )
        if response.status_code in (200, 201):
            return schema.model_validate_json(response.content)
        if response.status_code in (400, 404, 409, 422):
            error = response.json()
            if (
                isinstance(error, dict)
                and isinstance(error.get("code"), str)
                and isinstance(error.get("detail"), str)
            ):
                raise WarehouseError(
                    response.status_code, error["code"][:80], error["detail"][:300]
                )
    except (ValueError, ValidationError):
        raise _invalid() from None
    except httpx.HTTPError:
        pass
    raise WarehouseError(503, "unavailable", "仓库暂时无法确认结果，请保留原单号重试")


def read_balances(
    settings: Settings | Session | sessionmaker, sku_ids: list[UUID]
) -> dict[UUID, Balance]:
    from app.services import shop_stock

    if isinstance(settings, Session):
        return shop_stock.balances(settings, sku_ids)
    if isinstance(settings, sessionmaker):
        with settings() as db:
            return shop_stock.balances(db, sku_ids)
    ids = list(dict.fromkeys(sku_ids))
    result = {}
    for start in range(0, len(ids), 200):
        requested = ids[start : start + 200]
        response = _post(settings, "balances", {"sku_ids": list(map(str, requested))}, Balances)
        for row in response.balances:
            if row.sku_id not in requested or row.sku_id in result:
                raise _invalid()
            result[row.sku_id] = row
    return result


def history(settings: Settings, sku_id: UUID, db: Session) -> History:
    require_enabled(settings)
    source = db.scalar(
        select(WarehouseBinding.local_stock)
        .join(SKU, SKU.pn_id == WarehouseBinding.pn_id)
        .where(SKU.id == sku_id, WarehouseBinding.completed.is_(True))
    )
    if source is None or source != (settings.inventree_backend == "shop"):
        raise WarehouseError(409, "wrong_backend", "请核对该 PN 的期初与库房配置")
    if source:
        from app.services import shop_stock

        return shop_stock.history(db, sku_id)
    db.commit()
    return _post(settings, "history", {"sku_id": str(sku_id), "limit": 50}, History)


def get_offer(session: Session, sku_id: UUID) -> WarehouseOffer | None:
    return session.get(WarehouseOffer, sku_id)


def _project(session: Session, rows: list[Balance], *, creating=False) -> None:
    """先锁原 SKU 再更新投影。旧回执不能覆盖后发的余额。"""
    if not rows:
        return
    items = {x.sku_id: x for x in rows}
    skus = session.scalars(
        select(SKU)
        .where(SKU.id.in_(items.keys()))
        .order_by(SKU.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if len(items) != len(rows) or len(skus) != len(rows):
        raise _invalid()
    if session.scalar(
        select(WarehouseBinding.pn_id)
        .where(
            WarehouseBinding.pn_id.in_({sku.pn_id for sku in skus}),
            WarehouseBinding.local_stock.is_(True),
        )
        .limit(1)
    ):
        raise WarehouseError(409, "wrong_backend", "商城库房库存不可被外部余额覆盖")
    projections = {
        x.sku_id: x
        for x in session.scalars(
            select(WarehouseSku)
            .where(WarehouseSku.sku_id.in_(items.keys()))
            .execution_options(populate_existing=True)
        )
    }
    changed = []
    for sku in skus:
        row = items[sku.id]
        db = projections.get(sku.id)
        if db is None:
            if not creating:
                raise WarehouseError(409, "not_bound", "请先完成 PN 库存绑定")
            db = WarehouseSku(sku_id=sku.id, tracked=row.tracked)
            session.add(db)
        elif db.tracked != row.tracked:
            raise _invalid()
        elif db.version > row.version:
            continue
        elif db.version == row.version:
            if (db.on_hand, db.available, db.reserved) != (
                row.on_hand,
                row.available,
                row.reserved,
            ):
                raise _invalid()
            continue
        db.version = row.version
        db.available, db.on_hand, db.reserved = row.available, row.on_hand, row.reserved
        db.updated_at = now_utc()
        changed.append((sku, row))
    session.flush()
    for sku, row in changed:
        project_balance(session, sku, row.on_hand)


def project_balances(sessions, rows: list[Balance]) -> None:
    with sessions.begin() as session:
        _project(session, rows)


def _validate_serials(tracked: bool, quantity: int, serials: list[str]) -> None:
    if any(not sn.isprintable() for sn in serials):
        raise WarehouseError(422, "invalid_serial", "SN 不允许控制字符")
    if tracked and (len(serials) != quantity or len(set(serials)) != quantity):
        raise WarehouseError(422, "missing_serials", "追踪件需按件填写不重复的 SN")
    if not tracked and serials:
        raise WarehouseError(422, "unexpected_serials", "普通件按数量收发，请移除 SN")


def receive(sessions, settings: Settings, user_id: UUID, data: Receipt):
    from app.services import shop_stock

    require_enabled(settings)
    if settings.inventree_backend != "shop":
        raise WarehouseError(409, "wrong_backend", "批量收货仅支持商城库房")
    with shop_stock.transaction(sessions) as db:
        return shop_stock.receive(db, user_id, data)


def bind(sessions, settings: Settings, user_id: UUID, data: Bind) -> list[Balance]:
    require_enabled(settings)
    if settings.inventree_backend == "shop":
        from app.services import shop_stock

        with shop_stock.transaction(sessions) as db:
            return shop_stock.bind(db, user_id, data)
    _token(settings)
    # 两端没有跨库事务。先提交稳定的请求身份，调用期间不持有商城的行锁。
    with sessions.begin() as session:
        (pn,) = lock_writable_pns(session, [data.pn_id])
        skus = {
            x.grade: x
            for x in session.scalars(
                select(SKU).where(SKU.pn_id == pn.id).order_by(SKU.id).with_for_update()
            )
        }
        if set(skus) != {"good", "bad"}:
            raise HTTPException(409, "请先核对商品的好坏两档")
        existing = session.get(WarehouseBinding, pn.id)
        if existing and existing.local_stock:
            raise WarehouseError(409, "wrong_backend", "已由商城库房管理")
        opening = sorted(data.opening, key=lambda x: x.sku_id)
        for item in opening:
            _validate_serials(data.tracked, item.quantity, item.serials)
        if not existing or not existing.completed:
            actual = {s.id: s.qty_on_hand for s in skus.values() if s.qty_on_hand}
            if len(opening) != len(actual) or {x.sku_id: x.quantity for x in opening} != actual:
                raise HTTPException(409, "期初件数与当前库存不符，请刷新核对两档数量")
        payload = {
            "pn_id": str(pn.id),
            "pn": pn.pn_display,
            "good_sku_id": str(skus["good"].id),
            "bad_sku_id": str(skus["bad"].id),
            "tracked": data.tracked,
            "opening": [x.model_dump(mode="json") for x in opening],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if existing:
            if digest != existing.payload_hash:
                raise HTTPException(409, "该 PN 已有其他绑定或未确认的期初，请核对原单")
            request_id, creator = existing.request_id, existing.created_by
        else:
            request_id, creator = data.request_id, user_id
            key = session.scalar(
                insert(WarehouseBinding)
                .values(
                    pn_id=pn.id,
                    request_id=request_id,
                    created_by=user_id,
                    tracked=data.tracked,
                    completed=False,
                    created_at=now_utc(),
                    payload_hash=digest,
                )
                .on_conflict_do_nothing()
                .returning(WarehouseBinding.pn_id)
            )
            if not key:
                raise HTTPException(409, "绑定单号已被使用")
    try:
        result = _post(
            settings,
            "bind",
            {**payload, "actor": str(creator), "request_id": str(request_id)},
            Balances,
        )
    except WarehouseError as error:
        # 仅明确拒绝的业务校验允许重新填写。超时保留原单号。
        if error.status_code in (400, 422):
            with sessions.begin() as session:
                row = session.get(WarehouseBinding, data.pn_id, with_for_update=True)
                if row and not row.completed and row.request_id == request_id:
                    session.delete(row)
        raise
    _confirm_binding(sessions, data.pn_id, request_id, result.balances)
    return result.balances


def recover_binding(sessions, settings: Settings, pn_id: UUID, request_id: UUID) -> bool:
    """查原单，不重新发送期初，也不在商城保存用于重试的 SN 清单。"""
    result = _post(
        settings, "binding", {"pn_id": str(pn_id), "request_id": str(request_id)}, Balances
    )
    if not result.balances:
        return False
    _confirm_binding(sessions, pn_id, request_id, result.balances)
    return True


def _confirm_binding(sessions, pn_id: UUID, request_id: UUID, balances: list[Balance]) -> None:
    with sessions.begin() as session:
        row = session.get(WarehouseBinding, pn_id, with_for_update=True)
        if not row or row.request_id != request_id:
            raise _invalid()
        actual = dict(
            session.execute(select(SKU.id, SKU.qty_on_hand).where(SKU.pn_id == pn_id)).all()
        )
        if (
            len(balances) != 2
            or len(actual) != 2
            or {r.sku_id for r in balances} != actual.keys()
            or any(r.tracked != row.tracked for r in balances)
            or (
                not row.completed
                and any(r.on_hand != actual[r.sku_id] or r.reserved for r in balances)
            )
        ):
            raise _invalid()
        _project(session, balances, creating=True)
        if not row.completed:
            row.completed = True
            session.add(
                AuditLog(
                    actor_id=row.created_by,
                    action="warehouse_bind",
                    entity="pn",
                    entity_id=pn_id,
                    detail={
                        "request_id": str(request_id),
                        "tracked": row.tracked,
                        "opening": {str(key): value for key, value in actual.items()},
                    },
                )
            )


def execute_command(
    sessions,
    settings: Settings,
    *,
    request_id: UUID,
    actor: str,
    sku_id: UUID,
    action: str,
    location: str,
    quantity: int,
    expected_version: int,
    notes: str,
    destination: str = "",
    serials: list[str] | None = None,
    reservation_id: str = "",
) -> CommandResult:
    require_enabled(settings)
    payload = dict(
        request_id=str(request_id),
        actor=actor,
        sku_id=str(sku_id),
        action=action,
        location=location,
        quantity=quantity,
        expected_version=expected_version,
        notes=notes,
        destination=destination,
        serials=serials or [],
        reservation_id=reservation_id,
    )
    if settings.inventree_backend == "shop":
        from app.services import shop_stock

        with shop_stock.transaction(sessions) as db:
            return shop_stock.command(db, payload)
    with sessions() as session:
        sku = session.get(SKU, sku_id)
        local = session.get(WarehouseSku, sku_id)
        if not sku or not local:
            raise WarehouseError(409, "not_bound", "请先完成 PN 库存绑定")
        binding = session.get(WarehouseBinding, sku.pn_id)
        if not binding or binding.local_stock or not binding.completed:
            raise WarehouseError(409, "wrong_backend", "请核对该 PN 当前所属库房")
        pn = session.get(PN, sku.pn_id)
        if not pn.catalog_active or pn.merged_into_id:
            raise WarehouseError(409, "inactive", "商品已停用或合并")
        expected = {sku_id}
        if action == "regrade":
            expected = set(session.scalars(select(SKU.id).where(SKU.pn_id == sku.pn_id)))
        if action not in ("reserve", "release", "ship"):
            _validate_serials(local.tracked, quantity, serials or [])
    result = _post(settings, "command", payload, CommandResult)
    if result.request_id != request_id or {x.sku_id for x in result.balances} != expected:
        raise _invalid()
    try:
        project_balances(sessions, result.balances)
    except Exception:
        logger.exception("库存回执 %s 的本地投影失败", request_id)
        raise WarehouseError(
            503, "projection_failed", "库存服务已处理，商城同步失败，请使用原单号核对"
        ) from None
    return result
