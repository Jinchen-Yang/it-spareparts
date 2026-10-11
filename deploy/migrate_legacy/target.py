"""幂等写入独立新库；图片网络传输位于短事务之外。"""

from collections import Counter
from dataclasses import asdict
from pathlib import Path
from uuid import UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import func, inspect, select, text

from app.models import PN, SKU, AuditLog, Image, User
from app.services.image_processing import generate_thumbnail

from .source import MigrationError, Snapshot, SourceImage, digest, read_image
from .storage import MigrationStorage

NAMESPACE = UUID("12ca660d-7643-493c-9294-1c2b9e48eb69")


def identity(source_id: str, kind: str, value: str) -> UUID:
    return uuid5(NAMESPACE, f"{source_id}:{kind}:{value}")


def require_target(database, actor_id: UUID) -> None:
    schema = inspect(database.engine)
    required = {
        "pn": {"next_image_no", "ai_revision", "ai_field_revisions", "merged_into_id"},
        "image": {"file_no", "filename", "original_filename"},
        "sku": {"stock_revision"},
        "stock_txn": {"external_reference", "balance_after"},
        "agent_run": {"pn_id", "snapshot"},
        "pn_merge_reservation": {"pn_id", "merge_id"},
    }
    for table, columns in required.items():
        if not schema.has_table(table) or not columns.issubset(
            {column["name"] for column in schema.get_columns(table)}
        ):
            raise MigrationError("新库缺少云图库、AI、库存或别名迁移，先升级到当前 head")
    with database.sessions() as session:
        actor = session.get(User, actor_id)
        if actor is None or actor.role != "admin" or not actor.active:
            raise MigrationError("--actor-id 必须对应新系统有效管理员")


def review_target(database, snapshot: Snapshot, source_id: str) -> dict:
    """dry-run 同样核对新库幂等记录、状态冲突和库存上限，全程只读。"""
    from app.inventory_schemas import MAX_QUANTITY
    from app.models import PnMergeReservation, StockTxn

    increments = Counter()
    already_applied = 0
    with database.sessions() as session:
        previous = session.get(AuditLog, identity(source_id, "snapshot", source_id))
        if previous and previous.detail.get("fingerprint") != digest(
            {"source_fingerprint": snapshot.fingerprint}
        ):
            raise MigrationError("已迁移的旧记录发生变化，拒绝自动覆盖；请重新核对快照")
        pns = {
            pn.pn_norm: pn
            for pn in session.scalars(
                select(PN).where(PN.pn_norm.in_([pn.pn_norm for pn in snapshot.pns]))
            )
        }
        for pn in pns.values():
            if pn.merged_into_id is not None:
                raise MigrationError("目标 PN 已合并，需人工确认迁移映射，不自动转写主 PN")
            if session.get(PnMergeReservation, pn.id) is not None:
                raise MigrationError("目标 PN 正在合并，完成或取消后重新预检迁移")
        sku_by_pn = {
            sku.pn_id: sku
            for sku in session.scalars(
                select(SKU).where(SKU.pn_id.in_([pn.id for pn in pns.values()]), SKU.grade == "bad")
            )
        }
        for old in snapshot.accounts:
            reference = f"legacy:{source_id}:account:{old.source_id}"
            existing = session.scalar(
                select(StockTxn).where(StockTxn.external_reference == reference)
            )
            pn = pns.get(old.pn_norm)
            sku = sku_by_pn.get(pn.id) if pn else None
            if pn and sku is None:
                raise MigrationError("目标 PN 缺少坏件 SKU")
            if existing:
                if (
                    not sku
                    or existing.sku_id != sku.id
                    or existing.qty != old.quantity
                    or existing.kind != "opening"
                ):
                    raise MigrationError("已有期初流水与来源不一致，不能再次迁移")
                already_applied += 1
            else:
                increments[old.pn_norm] += old.quantity
        for pn_norm, quantity in increments.items():
            pn = pns.get(pn_norm)
            current = sku_by_pn[pn.id].qty_on_hand if pn else 0
            if quantity < 0 or current + quantity > MAX_QUANTITY:
                raise MigrationError("迁移期初会超过库存数量上限")
        for old in snapshot.images:
            pn = pns.get(old.pn_norm)
            if pn is None:
                continue
            existing = session.scalar(
                select(Image).where(Image.pn_id == pn.id, Image.sha256 == old.sha256)
            )
            if existing and existing.status == "deleted":
                raise MigrationError("同内容图片已被员工删除，不自动恢复；请人工确认")
            if existing and existing.status == "candidate":
                raise MigrationError("同内容图片位于候选区，先由员工决定是否入图集")
            if (
                existing
                and existing.status == "processing"
                and existing.id != identity(source_id, "image", f"{old.pn_norm}:{old.sha256}")
            ):
                raise MigrationError("同内容图片正在由其他操作处理，请稍后重试")
    return {
        "target_existing_pns": len(pns),
        "already_applied_accounts": already_applied,
        "pending_opening_bad_quantity": sum(increments.values()),
    }


def checkpoint(session, source_id, kind, source_key, payload, entity_id, actor_id):
    audit_id = identity(source_id, kind, source_key)
    fingerprint = digest(payload)
    existing = session.get(AuditLog, audit_id)
    if existing:
        if existing.detail.get("fingerprint") != fingerprint:
            raise MigrationError("已迁移的旧记录发生变化，拒绝自动覆盖；请重新核对快照")
        return True
    session.add(
        AuditLog(
            id=audit_id,
            actor_id=actor_id,
            action=f"legacy.{kind}",
            entity="migration",
            entity_id=entity_id,
            detail={"source_id": source_id, "source_key": source_key, "fingerprint": fingerprint},
        )
    )
    return False


def assert_migration_writable(session, pn):
    """调用方已持 PN 锁；迁移不擅自沿别名链更换目标。"""
    from app.services.alias_guard import assert_pn_writable

    if pn is None:
        raise MigrationError("迁移目标 PN 已不存在")
    try:
        assert_pn_writable(session, pn)
    except HTTPException:
        if pn.merged_into_id is not None:
            raise MigrationError("目标 PN 已合并，需人工确认迁移映射，不自动转写主 PN") from None
        raise MigrationError("目标 PN 正在合并，完成或取消后重新预检迁移") from None


def upsert_pns(database, snapshot, source_id, actor_id):
    from app.agents.jobs import enqueue_research, record_manual_fields

    result = {}
    for old in snapshot.pns:
        with database.sessions.begin() as session:
            # 同一 PN 的多个迁移进程串行化，新建 PN 前也有效。
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"legacy-pn:{old.pn_norm}"},
            )
            pn = session.scalar(select(PN).where(PN.pn_norm == old.pn_norm).with_for_update())
            if pn is None:
                pn = PN(
                    id=identity(source_id, "pn", old.pn_norm),
                    pn_norm=old.pn_norm,
                    pn_display=old.pn_display,
                    brand=old.brand,
                    category_major=old.category_major,
                    category_minor=old.category_minor,
                    summary=old.description,
                    source="self",
                    fill_status="needs_review",
                    created_by=actor_id,
                )
                session.add(pn)
                session.flush()
                pn.skus = [
                    SKU(
                        grade=grade,
                        description=old.description,
                        desc_status="needs_review" if old.description else "pending",
                    )
                    for grade in ("good", "bad")
                ]
                # 先完整落入两个SKU，再排研究；快照不能看到空的关系集合。
                session.flush()
                fields = [
                    name
                    for name in ("brand", "category_major", "category_minor", "summary")
                    if getattr(pn, name)
                ]
                if old.description:
                    fields.extend(("good_description", "bad_description"))
                record_manual_fields(pn, fields)
                assert_migration_writable(session, pn)
                enqueue_research(session, pn)
            else:
                assert_migration_writable(session, pn)
            # 已有 PN 不覆盖员工已修改的说明、品牌或库存。
            checkpoint(session, source_id, "pn", old.pn_norm, asdict(old), pn.id, actor_id)
            result[old.pn_norm] = pn.id
    return result


def prepare_image(database, old: SourceImage, info, source_id, pn_id, actor_id):
    from app.services.image_names import image_filename

    proposed_id = identity(source_id, "image", f"{old.pn_norm}:{info.sha256}")
    with database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update())
        assert_migration_writable(session, pn)
        existing = session.scalar(
            select(Image).where(Image.pn_id == pn_id, Image.sha256 == info.sha256)
        )
        if existing:
            if existing.status == "processing" and existing.id != proposed_id:
                raise MigrationError("同内容图片正在由其他操作处理，请稍后重试")
            if existing.status == "candidate":
                raise MigrationError("同内容图片位于候选区，先由员工决定是否入图集")
            if existing.status == "deleted":
                raise MigrationError("同内容图片已被员工删除，不自动恢复；请人工确认")
            if existing.status != "processing":
                checkpoint(
                    session, source_id, "image", old.source_id, asdict(old), existing.id, actor_id
                )
                return existing.id, None
            return existing.id, (existing.oss_key, existing.thumb_key)
        number = pn.next_image_no
        pn.next_image_no += 1
        filename = image_filename(pn, number, info.extension)
        key = f"img/{pn.id}/{filename}"
        thumb_key = f"thumb/{pn.id}/{proposed_id}.webp"
        image = Image(
            id=proposed_id,
            pn_id=pn.id,
            oss_key=key,
            thumb_key=thumb_key,
            file_no=number,
            filename=filename,
            original_filename=old.filename,
            width=info.width,
            height=info.height,
            bytes=info.bytes,
            content_type=info.content_type,
            sha256=info.sha256,
            source="legacy",
            status="processing",
            sort_order=0,
            thumbnail_status="pending",
            uploaded_by=actor_id,
        )
        session.add(image)
        session.flush()
        return image.id, (key, thumb_key)


def finish_image(database, old, image_id, source_id, pn_id, actor_id):
    with database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update())
        assert_migration_writable(session, pn)
        image = session.get(Image, image_id)
        if image.status == "processing":
            maximum = session.scalar(
                select(func.max(Image.sort_order)).where(
                    Image.pn_id == pn_id, Image.status == "gallery"
                )
            )
            image.sort_order = 0 if maximum is None else maximum + 1
            image.status = "gallery"
            image.thumbnail_status = "ready"
            pn.has_image = True
            pn.gallery_revision += 1
        elif image.status != "gallery":
            raise MigrationError("迁移中的图片状态发生变化，请人工核对")
        checkpoint(session, source_id, "image", old.source_id, asdict(old), image.id, actor_id)


def apply_snapshot(
    database,
    snapshot: Snapshot,
    *,
    source_id: str,
    actor_id: UUID,
    files_root: Path,
    provider: str,
    storage: MigrationStorage,
) -> dict:
    from app.services.inventory import apply_opening

    require_target(database, actor_id)
    review_target(database, snapshot, source_id)
    with database.sessions.begin() as session:
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"legacy-source:{source_id}"},
        )
        checkpoint(
            session,
            source_id,
            "snapshot",
            source_id,
            {"source_fingerprint": snapshot.fingerprint},
            actor_id,
            actor_id,
        )
    pns = upsert_pns(database, snapshot, source_id, actor_id)
    for old in snapshot.images:
        data, info = read_image(files_root, old, provider=provider)
        image_id, objects = prepare_image(
            database, old, info, source_id, pns[old.pn_norm], actor_id
        )
        if objects:
            key, thumbnail_key = objects
            # 仅迁移执行端一次性处理，不在应用服务器或 worker 引入读图链路。
            storage.put_verified(key, data, info.content_type)
            storage.put_verified(thumbnail_key, generate_thumbnail(data), "image/webp")
            finish_image(database, old, image_id, source_id, pns[old.pn_norm], actor_id)
    for old in snapshot.accounts:
        with database.sessions.begin() as session:
            sku = session.scalar(
                select(SKU).where(SKU.pn_id == pns[old.pn_norm], SKU.grade == "bad")
            )
            if sku is None:
                raise MigrationError("目标 PN 缺少坏件 SKU")
            reference = f"legacy:{source_id}:account:{old.source_id}"
            try:
                apply_opening(
                    session,
                    sku_id=sku.id,
                    quantity=old.quantity,
                    external_reference=reference,
                    actor_id=actor_id,
                    reason="旧系统迁移期初",
                    origin={
                        "source_reference": old.head,
                        "legacy_account_id": old.source_id,
                        "legacy_pn": old.pn_norm,
                        "legacy_description": old.description,
                    },
                )
            except HTTPException:
                pn = session.scalar(
                    select(PN)
                    .where(PN.id == sku.pn_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                assert_migration_writable(session, pn)
                raise MigrationError("期初入账被拒绝，请核对数量与来源记录后重试") from None
            # apply_opening 已先获取来源 advisory 锁；此时再持PN锁，避免相反锁序。
            # 相同来源的幂等返回也重新检查，避免预检后恰好完成别名合并。
            pn = session.scalar(
                select(PN)
                .where(PN.id == sku.pn_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            assert_migration_writable(session, pn)
            checkpoint(session, source_id, "account", old.source_id, asdict(old), sku.id, actor_id)
    with database.sessions() as session:
        image_count = session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == "legacy.image", AuditLog.detail["source_id"].astext == source_id
            )
        )
        account_count = session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == "legacy.account",
                AuditLog.detail["source_id"].astext == source_id,
            )
        )
        from app.models import StockTxn

        expected_references = [
            f"legacy:{source_id}:account:{old.source_id}" for old in snapshot.accounts
        ]
        opening = session.scalar(
            select(func.coalesce(func.sum(StockTxn.qty), 0)).where(
                StockTxn.external_reference.in_(expected_references)
            )
        )
    if (
        image_count != len(snapshot.images)
        or account_count != len(snapshot.accounts)
        or opening != sum(old.quantity for old in snapshot.accounts)
    ):
        raise MigrationError("目标审计条数或期初数量不一致，不能交付切换")
    return {
        "applied_image_references": image_count,
        "applied_accounts": account_count,
        "applied_pns": len(pns),
        "verified_opening_bad_quantity": opening,
    }
