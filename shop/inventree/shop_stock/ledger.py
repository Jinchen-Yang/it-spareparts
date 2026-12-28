"""One atomic posting boundary for stock, reservations and replay receipts."""

import hashlib
import json
from uuid import UUID

from django.db import connection, transaction
from part.models import Part

from . import contract
from .contract import ORDER_ACTIONS, Problem
from .inventory import load, lock
from .models import SKU, Movement, Product, Receipt


def begin(kind, body, request_id, actor):
    payload = json.dumps([kind, body], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    lock("shop:request:" + str(request_id))
    receipt, created = Receipt.objects.get_or_create(
        id=request_id,
        defaults={"actor": actor, "fingerprint": digest},
    )
    if receipt.fingerprint != digest:
        raise Problem("request_conflict", "同一业务号已用于不同请求，请核对原单")
    return receipt, not created


def skus():
    return SKU.objects.select_related("part", "product__template").order_by("grade")


def pair(pn_id):
    # One row serializes both grades, including zero stock, before reading physical inventory.
    Product.objects.select_for_update().get(pk=pn_id)
    rows = list(skus().filter(product_id=pn_id))
    if len(rows) != 2:
        raise Problem("inventory_inconsistent", "该 PN 缺少好件或坏件映射，请核查")
    return rows


def create_parts(pn_id, pn, grades, tracked, receipt):
    if SKU.objects.filter(pk__in=grades.values()).exists():
        raise Problem("binding_conflict", "SKU 已属于另一 PN")
    # Use immutable IPNs; display PN can be long, change or be reused after a merge.
    template = Part.objects.create(
        name=pn[:100],
        description=pn[:250],
        IPN=f"PN-{pn_id.hex}",
        is_template=True,
        virtual=True,
        trackable=False,
        salable=False,
    )
    product = Product.objects.create(id=pn_id, template=template, tracked=tracked, binding=receipt)
    for grade, sku_id in grades.items():
        label = "好件" if grade == "good" else "坏件"
        part = Part.objects.create(
            name=f"{label} {pn}"[:100],
            description=pn[:250],
            IPN=f"SKU-{sku_id.hex}",
            trackable=tracked,
            salable=True,
            variant_of=template,
        )
        SKU.objects.create(id=sku_id, product=product, part=part, grade=grade)


def balances_for(rows):
    inventory = load(rows)
    return [inventory[s.id].balance() for s in rows]


def record(receipt, sku, details):
    sku.version += 1
    sku.save(update_fields=["version"])
    Movement.objects.create(receipt=receipt, sku=sku, details=details)


def verify(actual, expected):
    # InvenTree can clamp requested decrements. Never commit a partial effect.
    if actual != expected:
        raise Problem("inventory_inconsistent", "库存变动与请求不符，已整笔回滚")


@transaction.atomic
def bind(body):
    data = contract.binding(body)
    receipt, replay = begin("bind", body, data["request_id"], data["actor"])
    pn_id = data["pn_id"]
    # Protect MPTT root allocation and both SKU identities during simultaneous first bind.
    lock("shop:part-tree")
    if not Product.objects.filter(pk=pn_id).exists():
        create_parts(pn_id, data["pn"], data["grades"], data["tracked"], receipt)
    elif not replay and data["opening"]:
        raise Problem("binding_conflict", "已绑定的商品不能再次导入期初")
    rows = pair(pn_id)
    if {s.grade: s.id for s in rows} != data["grades"] or rows[0].product.tracked != data[
        "tracked"
    ]:
        raise Problem("binding_conflict", "SKU 映射或追踪方式不一致，请先核对")
    if not replay and data["opening"]:
        inventory = load(rows, writing=True)
        for sku in rows:
            if entry := data["opening"].get(sku.id):
                details = dict(**entry, action="receive", notes="期初入库", destination="")
                try:
                    inventory[sku.id].physical(**details, other=None)
                except Problem as exc:
                    # Both variants are new. A duplicate can only be in this opening
                    # batch, so the caller can safely correct and resubmit the form.
                    if exc.code == "duplicate_serial":
                        raise Problem(exc.code, "好坏两档的期初序列号不能重复", 422) from exc
                    raise
                record(receipt, sku, dict(**details, before=0, after=entry["quantity"]))
    result = balances_for(rows)
    if not replay:
        for balance in result:
            if entry := data["opening"].get(UUID(balance["sku_id"])):
                verify(balance["on_hand"], entry["quantity"])
    return {"balances": result}


@transaction.atomic
def binding(body):
    """Confirm a timed-out bind without creating a receipt or changing stock."""
    contract.fields(body, "pn_id request_id")
    pn_id = contract.uid(body["pn_id"])
    request_id = contract.uid(body["request_id"])
    # Wait for any in-flight operation on this request before looking up its PN.
    lock("shop:request:" + str(request_id))
    product = Product.objects.select_for_update().filter(pk=pn_id).first()
    if not product:
        return {"balances": []}
    if product.binding_id != request_id:
        raise Problem("binding_conflict", "绑定回执与原单不符，请核对")
    return {"balances": balances_for(pair(pn_id))}


def expected_totals(before, action, qty, location):
    expected = before["on_hand"]
    if action == "count":
        old = sum(i["quantity"] for i in before["locations"] if i["location"] == location)
        expected += qty - old
    elif action == "receive":
        expected += qty
    elif action in ("ship", "issue", "regrade"):
        expected -= qty
    holds = before["reserved"]
    if action == "reserve":
        holds += qty
    elif action in ("ship", "release"):
        holds -= qty
    return expected, holds


@transaction.atomic
def command(body):
    data = contract.command(body)
    receipt, replay = begin("command", body, data["request_id"], data["actor"])
    sku_id = data["sku_id"]
    pn_id = SKU.objects.filter(pk=sku_id).values_list("product_id", flat=True).first()
    if pn_id is None:
        raise Problem("not_bound", "请先绑定 PN 和两档 SKU", 404)
    rows = pair(pn_id)
    sku = next(s for s in rows if s.id == sku_id)
    other = next(s for s in rows if s.id != sku_id)
    action = data["action"]
    affected = [sku, other] if action == "regrade" else [sku]
    response = {"request_id": str(receipt.pk), "replayed": replay}
    if replay:
        return dict(**response, balances=balances_for(affected))
    if data["expected_version"] != sku.version:
        raise Problem("stale_version", "库存版本变化，请刷新并重新确认")
    inventory = load(affected, writing=True)
    bucket = inventory[sku_id]
    before = bucket.balance()
    qty = data["quantity"]
    details = {
        k: data[k]
        for k in (
            "action",
            "quantity",
            "location",
            "destination",
            "serials",
            "notes",
        )
    }
    if action in ORDER_ACTIONS:
        ref = data["reservation_id"]
        lock("shop:reservation:" + ref)
        picked = bucket.order(action, qty, ref, data["notes"])
        details["reservation_id"] = ref
        details["serials"] = [bucket.rows[k].serial for k in picked if bucket.rows[k].serial]
    else:
        picked = bucket.physical(**details, other=other)
    total, reserved = expected_totals(before, action, qty, data["location"])
    record(
        receipt,
        sku,
        dict(
            **details,
            before=before["on_hand"],
            after=total,
            allocation=picked,
        ),
    )
    if action == "regrade":
        other_total = inventory[other.id].balance()["on_hand"]
        record(
            receipt,
            other,
            dict(
                **details,
                before=other_total,
                after=other_total + qty,
                from_sku_id=str(sku.id),
            ),
        )
    result = balances_for(affected)
    verify(result[0]["on_hand"], total)
    verify(result[0]["reserved"], reserved)
    if action == "regrade":
        verify(result[1]["on_hand"], other_total + qty)
    return dict(**response, balances=result)


@transaction.atomic
def balances(body):
    contract.fields(body, "sku_ids")
    values = body["sku_ids"]
    contract.check(isinstance(values, list) and len(values) <= 200)
    ids = [contract.uid(v) for v in values]
    # Stock rows, reservations and revisions must all come from the same committed state.
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    return {"balances": balances_for(list(skus().filter(id__in=ids)))}


def history(body):
    contract.fields(body, "sku_id", "limit")
    sku_id = contract.uid(body["sku_id"])
    limit = body.get("limit", 50)
    contract.check(type(limit) is int and 1 <= limit <= 50)
    entries = Movement.objects.select_related("receipt").filter(sku_id=sku_id).order_by("-id")
    return {
        "items": [
            dict(
                request_id=str(item.receipt_id),
                sku_id=str(item.sku_id),
                actor=item.receipt.actor,
                created_at=item.receipt.created_at.isoformat(),
                **{k: v for k, v in item.details.items() if k != "allocation"},
            )
            for item in entries[:limit]
        ]
    }
