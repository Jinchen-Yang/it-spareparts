"""单身份通知：锁外读当前目录，锁内幂等应用与回执；不操作全量水位。"""

from sqlalchemy import select, text

from app.catalog_import_models import CatalogDeliveryReceipt, CatalogImportConflict
from app.models import now_utc
from app.services.catalog_import import (
    NAMESPACE,
    _advisory_lock,
    _parse_upstream_time,
    apply_catalog_items,
)
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog
from app.services.pn import normalize_pn


class DeliveryCollision(Exception):
    """相同投递 UUID 不得指向另一身份。"""


def _replay(receipt, part_id):
    if receipt is None:
        return None
    if receipt.part_id != part_id:
        raise DeliveryCollision()
    return receipt.status


def _current_item(provider, part_id):
    items = provider.parts_by_ids([part_id])
    if len(items) != 1 or type(items[0].get("partId")) is not int:
        raise CatalogUnavailable("上游目录身份缺失或不匹配")
    item = items[0]
    pn_std = item.get("pnStd")
    merged_into = item.get("mergedIntoId")
    if (
        item["partId"] != part_id
        or not isinstance(pn_std, str)
        or not normalize_pn(pn_std)
        or len(normalize_pn(pn_std)) > 256
        or not isinstance(item.get("status"), str)
        or item.get("status") not in {"active", "merged"}
        or _parse_upstream_time(item.get("updatedAt")) is None
        or (
            item.get("status") == "merged"
            and (type(merged_into) is not int or not 1 <= merged_into <= 2**63 - 1)
        )
    ):
        raise CatalogUnavailable("上游目录快照格式无效")
    return item


def receive_delivery(sessions, settings, delivery_id, part_id, *, provider=None) -> str:
    # 已提交的重放不访问上游；即使随后上游不可用，原回执依然可读。
    with sessions() as session:
        session.execute(text("SET LOCAL statement_timeout = '5s'"))
        replayed = _replay(session.get(CatalogDeliveryReceipt, delivery_id), part_id)
    if replayed is not None:
        return replayed
    if provider is None:
        if not settings.itsp_catalog_url or not settings.itsp_catalog_token.get_secret_value():
            raise CatalogUnavailable("目录读取尚未配置")
        provider = ItspCatalog(
            str(settings.itsp_catalog_url), settings.itsp_catalog_token.get_secret_value()
        )
    item = _current_item(provider, part_id)
    with sessions.begin() as session:
        session.execute(text("SET LOCAL statement_timeout = '5s'"))
        # 批量页可能正持锁；短暂等待后让投递方持久重试，不长时间占用 HTTP 线程。
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        _advisory_lock(session)
        # 并发投递可在锁外重复读取，但这里只能有一次落库。
        replayed = _replay(session.get(CatalogDeliveryReceipt, delivery_id), part_id)
        if replayed is not None:
            return replayed
        now = now_utc()
        counts = apply_catalog_items(session, [item], now)
        session.flush()
        has_conflict = session.scalar(
            select(CatalogImportConflict.id)
            .where(
                CatalogImportConflict.source_namespace == NAMESPACE,
                CatalogImportConflict.part_id == part_id,
                CatalogImportConflict.status == "open",
            )
            .limit(1)
        )
        status = (
            "conflict"
            if has_conflict is not None
            else "applied"
            if any(
                counts[key] for key in ("created", "bound", "updated", "tombstone", "deactivated")
            )
            else "unchanged"
        )
        session.add(
            CatalogDeliveryReceipt(
                delivery_id=delivery_id,
                part_id=part_id,
                status=status,
                upstream_updated_at=_parse_upstream_time(item["updatedAt"]),
                received_at=now,
            )
        )
    return status
