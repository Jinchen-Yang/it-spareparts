"""All physical quantities are derived from (and posted through) InvenTree StockItem."""

from collections import Counter
from hashlib import sha256

from company.models import Company
from django.db import connection
from stock.models import StockItem, StockLocation
from stock.status_codes import StockStatus

from .contract import HOLD, Problem, check
from .models import Reservation

OK = StockStatus.OK.value
QUARANTINED = StockStatus.QUARANTINED.value


def lock(key):
    """Serialize creation of identities which do not yet have a row to lock."""
    key_id = int.from_bytes(sha256(key.encode()).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key_id])


def bin_for(code):
    location = StockLocation.objects.filter(name=code, parent=None).first()
    if location is None:
        # Root creation in InvenTree's location tree can shift sibling tree IDs.
        lock("shop:location-tree")
        location, _ = StockLocation.objects.get_or_create(name=code, parent=None)
    if location.external or location.structural:
        raise Problem("invalid_location", "不能使用外部或结构库位")
    return location


def status_for(location):
    return QUARANTINED if location.name == HOLD else OK


def load(skus, *, writing=False):
    """Fetch the physical rows and all open reservations for a consistent PN snapshot."""
    by_part = {s.part_id: s for s in skus}
    inventory = {s.id: Inventory(s) for s in skus}
    rows = (
        StockItem.objects.filter(
            part_id__in=by_part,
            quantity__gt=0,
            customer=None,
            sales_order=None,
            consumed_by=None,
            belongs_to=None,
            is_building=False,
        )
        .select_related("location", "part")
        .order_by("pk")
    )
    if writing:
        rows = rows.select_for_update(of=("self",))
    for row in rows:
        bucket = inventory[by_part[row.part_id].id]
        if (
            not row.location
            or row.location.parent_id is not None
            or row.location.external
            or row.location.structural
            or row.status != status_for(row.location)
            or row.quantity != int(row.quantity)
            or bool(row.serial) != bucket.sku.product.tracked
            or (row.serial and row.quantity != 1)
        ):
            raise Problem("inventory_inconsistent", "库存行与追踪策略不符，请核账")
        bucket.rows[row.pk] = row
    for hold in Reservation.objects.filter(sku_id__in=inventory, state="reserved"):
        bucket = inventory[hold.sku_id]
        for key, number in hold.allocation.items():
            bucket.reserved[int(key)] += number
    for bucket in inventory.values():
        for key, number in bucket.reserved.items():
            row = bucket.rows.get(key)
            if not row or row.quantity < number or not eligible(row):
                raise Problem("inventory_inconsistent", "订单占用与实物不符，请核账")
    return inventory


def eligible(row):
    return row.status == OK and row.location.name != HOLD


def insufficient():
    raise Problem("insufficient_stock", "足额可用库存不足，请核对库位、数量和占用")


def increase(sku, location, quantity, serials, notes):
    if sku.product.tracked:
        known = {
            row.serial: row
            for row in StockItem.objects.filter(
                part__variant_of=sku.product.template,
                serial__in=serials,
            ).select_for_update()
        }
        for serial in serials:
            row = known.get(serial)
            if row is None:
                StockItem(
                    part=sku.part,
                    location=location,
                    serial=serial,
                    quantity=1,
                    status=status_for(location),
                ).save(notes=notes)
            elif row.customer_id and row.part_id == sku.part_id and location.name == HOLD:
                row.return_to_stock(
                    location,
                    user=None,
                    notes=notes,
                    status=QUARANTINED,
                    merge=False,
                )
            elif row.customer_id:
                raise Problem("return_to_hold", "已出库序列号须按原件况退至 HOLD 库位")
            else:
                raise Problem("duplicate_serial", "序列号已入库，请核对好坏两档")
        return
    StockItem(
        part=sku.part,
        location=location,
        quantity=quantity,
        status=status_for(location),
    ).save(notes=notes)


def remove(row, amount, notes):
    if row.serial:
        # Preserve the same serial on dispatch and on a later quarantined return.
        lock("shop:customer")
        customer, _ = Company.objects.get_or_create(
            name="Shop",
            defaults={"is_customer": True, "is_supplier": False},
        )
        row.allocateToCustomer(customer, user=None, notes=notes)
    elif not row.take_stock(amount, user=None, notes=notes):
        insufficient()


class Inventory:
    """One SKU snapshot. Discard after posting and read back within the same transaction."""

    def __init__(self, sku):
        self.sku = sku
        self.rows = {}
        self.reserved = Counter()

    def balance(self):
        bins = {}
        available = on_hand = 0
        for pk, row in self.rows.items():
            name = row.location.name
            item = bins.setdefault(name, dict(location=name, quantity=0, reserved=0, serials=[]))
            quantity = int(row.quantity)
            item["quantity"] += quantity
            item["reserved"] += self.reserved[pk]
            if row.serial:
                item["serials"].append(row.serial)
            on_hand += quantity
            if eligible(row):
                available += quantity - self.reserved[pk]
        if on_hand > 2_000_000_000:
            raise Problem("capacity_exceeded", "本档库存超过允许上限")
        return dict(
            sku_id=str(self.sku.id),
            version=self.sku.version,
            tracked=self.sku.product.tracked,
            on_hand=on_hand,
            reserved=self.reserved.total(),
            available=available,
            locations=[bins[name] for name in sorted(bins)],
        )

    def pick(self, quantity, location="", serials=()):
        """Plan the full quantity before mutating any row. Iterate in stable PK order."""
        serial_filter = set(serials)
        picked = {}
        for pk, row in self.rows.items():
            if location and row.location.name != location:
                continue
            if not eligible(row) and not (location == HOLD and row.status == QUARANTINED):
                continue
            if serial_filter and row.serial not in serial_filter:
                continue
            amount = min(quantity, int(row.quantity) - self.reserved[pk])
            if amount:
                picked[pk] = amount
                quantity -= amount
            if quantity == 0:
                break
        if quantity:
            insufficient()
        return picked

    def order(self, action, quantity, reservation_id, notes):
        if action == "reserve":
            if Reservation.objects.filter(pk=reservation_id).exists():
                raise Problem("reservation_conflict", "该订单行已有占用记录")
            picked = self.pick(quantity)
            Reservation.objects.create(
                id=reservation_id,
                quantity=quantity,
                sku=self.sku,
                allocation=picked,
            )
        else:
            hold = (
                Reservation.objects.select_for_update()
                .filter(
                    pk=reservation_id,
                    sku=self.sku,
                    state="reserved",
                    quantity=quantity,
                )
                .first()
            )
            if hold is None:
                raise Problem("reservation_conflict", "占用记录不存在、件数不匹配或已处理")
            picked = {int(k): v for k, v in hold.allocation.items()}
            if action == "ship":
                for pk, amount in picked.items():
                    remove(self.rows[pk], amount, notes)
            hold.state = "shipped" if action == "ship" else "released"
            hold.save(update_fields=["state"])
        return picked

    def count(self, location, quantity, serials, notes):
        rows = [r for r in self.rows.values() if r.location.name == location]
        if self.sku.product.tracked:
            if {r.serial for r in rows} != set(serials):
                raise Problem("serial_mismatch", "序列号盘点不符，请核实后按实物逐件收发或移库")
            for row in rows:
                row.stocktake(1, user=None, notes=notes)
            return
        total = sum(int(r.quantity) for r in rows)
        if not rows and quantity:
            increase(self.sku, bin_for(location), quantity, [], notes)
        elif rows and quantity >= total:
            row = rows[0]
            row.stocktake(int(row.quantity) + quantity - total, user=None, notes=notes)
        elif quantity < total:
            for pk, amount in self.pick(total - quantity, location).items():
                row = self.rows[pk]
                row.stocktake(int(row.quantity) - amount, user=None, notes=notes)

    def physical(self, action, quantity, location, destination, serials, notes, other):
        if self.sku.product.tracked:
            check(len(serials) == quantity, "请为每件实物填写唯一序列号")
        else:
            check(not serials, "按数量管理的商品不登记序列号")
        if action == "receive":
            target = bin_for(location)
            existing = next(
                (
                    r
                    for r in self.rows.values()
                    if r.location_id == target.pk and r.status == status_for(target)
                ),
                None,
            )
            if self.sku.product.tracked or not existing:
                increase(self.sku, target, quantity, serials, notes)
            elif not existing.add_stock(quantity, user=None, notes=notes):
                raise Problem("inventory_inconsistent", "追加库存失败，已回滚")
        elif action == "count":
            self.count(location, quantity, serials, notes)
        else:
            if action == "issue":
                check(location != HOLD, "待检件不可出库，请验收后移库")
            picked = self.pick(quantity, location, serials)
            if action == "transfer":
                target = bin_for(destination)
            for pk, amount in picked.items():
                row = self.rows[pk]
                if action == "issue":
                    remove(row, amount, notes)
                elif action == "transfer":
                    if not row.move(
                        target, notes, None, quantity=amount, status=status_for(target)
                    ):
                        insufficient()
                elif action == "regrade":
                    if amount < row.quantity:
                        row = row.splitStock(amount, user=None, notes=notes)
                        if row is None:
                            insufficient()
                    row.convert_to_variant(other.part, user=None, notes=notes)
            return picked
        return {}
