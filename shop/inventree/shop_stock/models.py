"""Stable Shop identifiers and receipts, never a second inventory balance."""

from django.db import models


class Product(models.Model):
    id = models.UUIDField(primary_key=True)  # Shop PN UUID
    template = models.OneToOneField("part.Part", on_delete=models.PROTECT)
    tracked = models.BooleanField()
    binding = models.OneToOneField("Receipt", null=True, on_delete=models.PROTECT)


class SKU(models.Model):
    id = models.UUIDField(primary_key=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    part = models.OneToOneField("part.Part", on_delete=models.PROTECT)
    grade = models.CharField(max_length=4)
    version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "grade"], name="shop_pn_grade"),
            models.CheckConstraint(
                condition=models.Q(grade__in=["good", "bad"]), name="shop_grade"
            ),
        ]


class Reservation(models.Model):
    """Order-line holds pin actual InvenTree StockItem PKs until release or ship."""

    id = models.CharField(primary_key=True, max_length=160)
    sku = models.ForeignKey(SKU, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    # StockItem PK -> quantity. Depleted rows may disappear after fulfilment.
    allocation = models.JSONField()
    state = models.CharField(max_length=10, default="reserved")

    class Meta:
        indexes = [models.Index(fields=["sku", "state"], name="shop_sku_reservation")]


class Receipt(models.Model):
    id = models.UUIDField(primary_key=True)
    fingerprint = models.CharField(max_length=64)
    actor = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)


class Movement(models.Model):
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT)
    sku = models.ForeignKey(SKU, on_delete=models.PROTECT)
    details = models.JSONField()  # immutable command, physical allocations and resulting balance

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sku", "receipt"], name="shop_movement_once"),
        ]
        indexes = [models.Index(fields=["sku", "-id"], name="shop_sku_history")]
