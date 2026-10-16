"""共享收件箱业务事务；网络处理在独立持久队列，不在HTTP请求内搬图。"""

from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.inbox_models import ImageInbox, InboxJob
from app.inbox_schemas import InboxItem
from app.models import PN, AuditLog, UploadIntent, User, now_utc
from app.services.gallery import lock_pn
from app.services.registration import owned_ticket
from app.services.resumable import assert_ready


def audit(session, row, actor, action, detail=None):
    session.add(
        AuditLog(
            actor_id=actor,
            action=action,
            entity="image_inbox",
            entity_id=row.id,
            detail=detail or {},
        )
    )


def touch(row):
    row.revision += 1
    row.updated_at = now_utc()


def locked(session, identifier):
    row = session.scalar(
        select(ImageInbox)
        .where(ImageInbox.id == identifier)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, "收件箱照片不存在")
    return row


def check_revision(row, expected):
    if row.revision != expected:
        raise HTTPException(409, "照片待办已被更新，请刷新后重试")


def enqueue(session, row, kind, *, retry=False):
    job = session.scalar(select(InboxJob).where(InboxJob.inbox_id == row.id, InboxJob.kind == kind))
    if job is None:
        job = InboxJob(inbox_id=row.id, kind=kind)
        session.add(job)
    elif retry and job.status in {"failed", "done", "cancelled"}:
        job.status = "queued"
        job.attempts = 0
        job.available_at = now_utc()
        job.lease_token = job.lease_until = None
        job.error_code = job.error_message = None
        job.finished_at = None
    return job


def _candidates_payload(row):
    """把历代存储结构统一解析成（候选列表，识别品类，置信度）。

    当前写入是纯列表，识别品类挂在每个候选元素上（所有元素一致，取首个
    有效值）；更早的纯列表没有品类字段；本分支未发布的中间版本曾写
    {"items": …} 外层 dict，读取继续兼容。候选元素含额外字段对旧版
    list[RecognizedCandidate] 校验是安全的（忽略额外字段）。
    """
    stored = row.candidates
    if isinstance(stored, dict):
        items = stored.get("items")
        category = stored.get("item_category")
        confidence = stored.get("category_confidence")
    elif isinstance(stored, list):
        items = stored
        category = confidence = None
        for element in stored:
            if not isinstance(element, dict):
                continue
            if category is None:
                value = element.get("item_category")
                if isinstance(value, str) and value:
                    category = value
            if confidence is None:
                value = element.get("category_confidence")
                # bool 是 int 子类：JSONB 里的 true 不能当置信度 1.0 展示。
                if type(value) in (int, float):
                    confidence = value
    else:
        return [], None, None
    return (
        items if isinstance(items, list) else [],
        category if isinstance(category, str) and category else None,
        confidence if type(confidence) in (int, float) else None,
    )


def serialize(session, row, storage):
    jobs = list(session.scalars(select(InboxJob).where(InboxJob.inbox_id == row.id)))
    order = {"receive": 0, "archive": 1, "thumbnail": 2, "recognize": 3}
    active = sorted(
        (j for j in jobs if j.status not in {"done", "cancelled"}), key=lambda j: order[j.kind]
    )
    job = active[0] if active else None

    def person(identifier):
        user = session.get(User, identifier) if identifier else None
        return dict(id=user.id, username=user.username) if user else None

    visible = row.received_at is not None and row.status != "deleted"
    candidates, item_category, category_confidence = _candidates_payload(row)
    return InboxItem(
        id=row.id,
        upload_id=row.upload_id,
        group_id=row.group_id,
        client_order=row.client_order,
        source=row.source,
        filename=row.filename,
        status=row.status,
        revision=row.revision,
        processing_stage=job.kind if job else None,
        task_status=job.status if job else None,
        error_code=job.error_code if job else None,
        error_message=job.error_message if job else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
        uploaded_by=person(row.uploaded_by),
        claimed_by=person(row.claimed_by),
        claim_expires_at=row.claim_expires_at,
        classified_by=person(row.classified_by),
        pn_id=row.target_pn_id,
        image_id=row.image_id,
        url=storage.signed_get(row.durable_key) if visible else None,
        thumb_url=storage.signed_get(row.thumb_key) if visible and row.thumb_key else None,
        width=row.width,
        height=row.height,
        bytes=row.bytes,
        candidates=candidates,
        recognition_item_category=item_category,
        recognition_category_confidence=category_confidence,
        recognition_requested=row.recognition_requested,
        recognition_status=row.recognition_status,
        recognition_error=row.recognition_error,
    )


def receive(session, actor, payload):
    ticket = owned_ticket(session, payload.upload_id, actor, lock=True)
    original = session.scalar(select(ImageInbox).where(ImageInbox.upload_id == ticket.id))
    intake = payload.model_dump(mode="json", exclude={"upload_id"})
    if original:
        if original.intake_payload != intake:
            raise HTTPException(409, "此上传已进入收件箱，接收参数不能改动")
        session.commit()
        return original
    assert_ready(session, ticket)
    if ticket.consumed_image_id or session.get(UploadIntent, ticket.id):
        raise HTTPException(409, "图片已进入原图库登记，不能重复进入收件箱")
    if ticket.expires_at <= now_utc():
        raise HTTPException(410, "上传凭证已过期，请重新选择照片上传")
    if ticket.target_pn_id is not None and ticket.target_pn_id != payload.target_pn_id:
        raise HTTPException(409, "该上传已绑定其他PN，不能改变原人工选择")
    if payload.target_pn_id:
        pn = lock_pn(session, payload.target_pn_id)
        if not pn.catalog_active:
            raise HTTPException(409, "目标PN已停用，请重新选择")
    identifier = uuid4()
    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[ticket.content_type]
    row = ImageInbox(
        id=identifier,
        upload_id=ticket.id,
        group_id=payload.group_id or identifier,
        client_order=payload.client_order,
        source=payload.source,
        filename=ticket.filename,
        uploaded_by=actor,
        durable_key=f"img/inbox/{identifier}/original.{extension}",
        bytes=ticket.bytes,
        content_type=ticket.content_type,
        recognition_requested=payload.recognize,
        target_pn_id=payload.target_pn_id,
        classified_by=actor if payload.target_pn_id else None,
        is_defect=payload.is_defect,
        intake_payload=intake,
    )
    session.add(row)
    session.flush()
    enqueue(session, row, "receive")
    audit(
        session,
        row,
        actor,
        "inbox.receive",
        dict(
            upload_id=str(ticket.id),
            target_pn_id=str(payload.target_pn_id) if payload.target_pn_id else None,
        ),
    )
    session.commit()
    return row


def claim(session, identifier, actor, payload):
    row = locked(session, identifier)
    check_revision(row, payload.expected_revision)
    if row.status not in {"receiving", "ready", "failed"}:
        raise HTTPException(409, "此照片已进入归档，不能认领")
    if (
        row.claimed_by
        and row.claimed_by != actor
        and row.claim_expires_at > now_utc()
        and not payload.take_over
    ):
        raise HTTPException(409, "其他员工已认领；确认接手后可继续")
    previous = row.claimed_by
    row.claimed_by = actor
    row.claim_expires_at = now_utc() + timedelta(minutes=15)
    touch(row)
    audit(
        session,
        row,
        actor,
        "inbox.claim",
        dict(previous=str(previous) if previous else None, take_over=payload.take_over),
    )
    session.commit()
    return row


def release_claim(session, identifier, actor, expected):
    row = locked(session, identifier)
    check_revision(row, expected)
    if row.claimed_by not in {None, actor}:
        raise HTTPException(403, "只能释放自己的认领")
    row.claimed_by = row.claim_expires_at = None
    touch(row)
    audit(session, row, actor, "inbox.release_claim")
    session.commit()
    return row


def confirm(session, identifier, actor, payload):
    row = locked(session, identifier)
    target = payload.model_dump(mode="json", exclude={"expected_revision", "idempotency_key"})
    if row.assignment_key == payload.idempotency_key:
        if row.assignment_payload != target:
            raise HTTPException(409, "相同确认请求的目标不能改动")
        session.commit()
        return row
    check_revision(row, payload.expected_revision)
    if row.status != "ready":
        raise HTTPException(409, "请等服务端收妥照片后再确认归类")
    if row.claimed_by and row.claimed_by != actor and row.claim_expires_at > now_utc():
        raise HTTPException(409, "此照片由其他员工认领，请先明确接手")
    if row.assignment_key:
        raise HTTPException(409, "此照片已有固定归档意图，请刷新查看")
    if payload.new_pn:
        from app.services.pn import create_pending_pn, normalize_pn

        existing = session.scalar(select(PN).where(PN.pn_norm == normalize_pn(payload.new_pn)))
        if existing is not None:
            raise HTTPException(
                409, dict(message="该PN已存在，请人工选择已有商品", pn_id=str(existing.id))
            )
        try:
            pn = create_pending_pn(session, payload.new_pn, actor, source="inbox")
        except IntegrityError:
            session.rollback()
            raise HTTPException(409, "该PN刚被其他员工创建，请刷新后人工选择已有商品") from None
    else:
        pn = lock_pn(session, payload.pn_id)
        if not pn.catalog_active:
            raise HTTPException(409, "目标PN已停用，请重新选择")
    row.target_pn_id = pn.id
    row.classified_by = actor
    row.is_defect = payload.is_defect
    row.assignment_key = payload.idempotency_key
    row.assignment_payload = target
    row.status = "assigning"
    touch(row)
    enqueue(session, row, "archive")
    audit(
        session,
        row,
        actor,
        "inbox.confirm",
        dict(pn_id=str(pn.id), new_pn=payload.new_pn is not None),
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "PN或确认请求已被另一操作建立，请刷新后明确选择") from None
    return row


def request_recognition(session, identifier, actor, expected):
    row = locked(session, identifier)
    check_revision(row, expected)
    if row.status != "ready":
        raise HTTPException(409, "仅待归类且已收妥照片可识别")
    job = enqueue(session, row, "recognize", retry=True)
    if job.status == "running":
        raise HTTPException(409, "此照片正在识别，请稍候")
    row.recognition_requested = True
    row.recognition_status = "pending"
    row.recognition_error = None
    touch(row)
    audit(session, row, actor, "inbox.recognize")
    session.commit()
    return row


def retry(session, identifier, actor, expected):
    row = locked(session, identifier)
    check_revision(row, expected)
    if row.status == "deleted":
        raise HTTPException(409, "已删除照片不能重试")
    jobs = list(
        session.scalars(
            select(InboxJob).where(InboxJob.inbox_id == row.id, InboxJob.status == "failed")
        )
    )
    if not jobs:
        raise HTTPException(409, "当前没有失败任务；后台会自动继续等待中的任务")
    for job in jobs:
        enqueue(session, row, job.kind, retry=True)
        if job.kind == "receive":
            row.status = "receiving"
        elif job.kind == "archive":
            row.status = "assigning"
        elif job.kind == "recognize":
            row.recognition_status = "pending"
            row.recognition_error = None
    touch(row)
    audit(session, row, actor, "inbox.retry", dict(stages=[j.kind for j in jobs]))
    session.commit()
    return row


def soft_delete(session, identifier, actor, expected):
    row = locked(session, identifier)
    check_revision(row, expected)
    if row.claimed_by and row.claimed_by != actor and row.claim_expires_at > now_utc():
        raise HTTPException(409, "此照片由其他员工认领，请先明确接手")
    if row.status in {"assigning", "assigned"} or row.image_id or row.assignment_key:
        raise HTTPException(409, "已归档或正在归档的图片请到商品图库处理")
    row.status = "deleted"
    row.deleted_at = now_utc()
    touch(row)
    for job in session.scalars(select(InboxJob).where(InboxJob.inbox_id == row.id)):
        if job.status != "done":
            job.status = "cancelled"
            job.lease_token = job.lease_until = None
    audit(session, row, actor, "inbox.delete", dict(original_retained=True))
    session.commit()
    return row
