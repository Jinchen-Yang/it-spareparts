"""持久收件箱队列：租约防迟到写入，原接收/归档意图在故障后继续。"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from threading import Event, Thread
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, case, or_, select

from app.inbox_models import ImageInbox, InboxJob
from app.models import Image, UploadSession, now_utc
from app.services import inbox
from app.services.cloud_service import CloudPaused, is_paused
from app.services.gallery import lock_pn
from app.services.image_processing import ImageValidationError
from app.services.registration import publish_remote_image, reserve_remote_image
from app.services.storage import ObjectConflict, ObjectNotFound
from app.services.vision import VisionError, create_vision

LEASE_SECONDS = 240
MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)
ALL_KINDS = ("receive", "archive", "thumbnail", "recognize")


class LostLease(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    inbox_id: UUID
    token: UUID
    kind: str


def _claim(sessions, kinds=ALL_KINDS):
    with sessions.begin() as session:
        paused = is_paused(session)
        # 暂停时也将过期running变为可解释等待态；不消耗一次云故障的业务预算。
        if paused:
            for job in session.scalars(
                select(InboxJob)
                .where(InboxJob.status == "running", InboxJob.lease_until <= now_utc())
                .with_for_update(skip_locked=True)
            ):
                job.status = "waiting_cloud"
                job.attempts = max(0, job.attempts - 1)
                job.lease_token = job.lease_until = None
                job.error_code = "cloud_paused"
                job.error_message = "云图片服务暂停，服务恢复后继续原任务"
            return None
        pair = session.execute(
            select(ImageInbox, InboxJob)
            .join(InboxJob)
            .where(
                ImageInbox.status != "deleted",
                InboxJob.kind.in_(kinds),
                InboxJob.available_at <= now_utc(),
                or_(
                    InboxJob.status.in_(["queued", "waiting_cloud"]),
                    and_(InboxJob.status == "running", InboxJob.lease_until <= now_utc()),
                ),
            )
            .order_by(
                case((InboxJob.kind == "receive", 0), (InboxJob.kind == "archive", 1), else_=2),
                InboxJob.created_at,
                InboxJob.id,
            )
            .with_for_update(of=[ImageInbox, InboxJob], skip_locked=True)
            .limit(1)
        ).first()
        if not pair:
            return None
        row, job = pair
        # 进程崩溃可能绕过_fail；领取本身也必须执行预算上限，避免永久running。
        if job.attempts >= MAX_ATTEMPTS:
            job.status = "failed"
            job.error_code = "retry_exhausted"
            job.error_message = "后台处理多次中断，照片和进度已保留，请核对后重试"
            job.finished_at = now_utc()
            job.lease_token = job.lease_until = None
            if job.kind in {"receive", "archive"}:
                row.status = "failed"
            elif job.kind == "recognize":
                row.recognition_status = "failed"
                row.recognition_error = job.error_message
            inbox.touch(row)
            inbox.audit(session, row, None, "inbox.retry_exhausted", dict(stage=job.kind))
            return None
        job.status = "running"
        job.attempts += 1
        job.lease_token = uuid4()
        job.lease_until = now_utc() + timedelta(seconds=LEASE_SECONDS)
        job.error_code = job.error_message = None
        return Claim(job.id, row.id, job.lease_token, job.kind)


def _live(session, claim):
    row = inbox.locked(session, claim.inbox_id)
    job = session.scalar(
        select(InboxJob)
        .where(InboxJob.id == claim.job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        row.status == "deleted"
        or not job
        or job.status != "running"
        or job.lease_token != claim.token
        or job.lease_until <= now_utc()
    ):
        raise LostLease()
    return row, job


def _snapshot(sessions, claim):
    with sessions.begin() as session:
        row, job = _live(session, claim)
        job.lease_until = now_utc() + timedelta(seconds=LEASE_SECONDS)
        return row


def _finish(session, row, job):
    job.status = "done"
    job.finished_at = now_utc()
    job.lease_token = job.lease_until = None
    job.error_code = job.error_message = None
    inbox.touch(row)


def _valid_info(row, info):
    if (
        info.bytes != row.bytes
        or info.content_type != row.content_type
        or (row.sha256 and row.sha256 != info.sha256)
    ):
        raise ObjectConflict("收件箱图片内容或大小已改变")
    if row.width and (row.width, row.height) != (info.width, info.height):
        raise ObjectConflict("收件箱图片尺寸已改变")


def _receive(sessions, claim, cloud):
    row = _snapshot(sessions, claim)
    with sessions() as session:
        source = session.get(UploadSession, row.upload_id).staging_key
    if row.sha256:
        try:
            info = cloud.inspect(row.durable_key, row.content_type)
        except ObjectNotFound:
            info = None
        if info is not None:
            _valid_info(row, info)
    else:
        info = None
    if info is None:
        source_info = cloud.inspect(source, row.content_type)
        _valid_info(row, source_info)
        with sessions.begin() as session:
            current, job = _live(session, claim)
            if current.sha256 and current.sha256 != source_info.sha256:
                raise ObjectConflict("原上传内容已改变")
            current.sha256 = source_info.sha256
            current.source_etag = source_info.source_etag
            current.width, current.height = source_info.width, source_info.height
        row = _snapshot(sessions, claim)
        cloud.copy(
            source,
            row.durable_key,
            row.source_etag,
            sha256=row.sha256,
            content_type=row.content_type,
            expected_bytes=row.bytes,
        )
        row = _snapshot(sessions, claim)
        info = cloud.inspect(row.durable_key, row.content_type)
        _valid_info(row, info)
    with sessions.begin() as session:
        row, job = _live(session, claim)
        _valid_info(row, info)
        row.received_at = now_utc()
        row.source_etag = info.source_etag
        row.status = "assigning" if row.target_pn_id else "ready"
        _finish(session, row, job)
        inbox.enqueue(session, row, "thumbnail")
        if row.target_pn_id:
            inbox.enqueue(session, row, "archive")
        elif row.recognition_requested:
            inbox.enqueue(session, row, "recognize")
        inbox.audit(
            session, row, None, "inbox.received", dict(verified_sha256=True, bytes=row.bytes)
        )


def _thumbnail(sessions, claim, cloud):
    row = _snapshot(sessions, claim)
    if row.received_at is None:
        raise ObjectConflict("收件箱原图尚未收妥")
    key = f"thumb/inbox/{row.id}/{row.sha256}.webp"
    cloud.thumbnail(row.durable_key, key, expected_sha256=row.sha256, expected_bytes=row.bytes)
    with sessions.begin() as session:
        row, job = _live(session, claim)
        row.thumb_key = key
        _finish(session, row, job)


def _recognize(sessions, claim, cloud, storage, vision):
    from time import perf_counter

    from app.api.recognize import _normalized_candidates, _normalized_categories
    from app.services.recognition_categories import recognition_category_options
    from app.services.recognition_matches import match_recognized_candidates

    row = _snapshot(sessions, claim)
    if row.status != "ready":
        with sessions.begin() as session:
            row, job = _live(session, claim)
            _finish(session, row, job)
        return
    # 品类列表读取与提交先于云调用；模型等待期间不持有数据库事务。
    with sessions.begin() as session:
        categories = recognition_category_options(session)
    cloud_started = perf_counter()
    remote = cloud.recognition(row.durable_key, row.content_type)
    cloud_ms = (perf_counter() - cloud_started) * 1000
    _snapshot(sessions, claim)
    model_started = perf_counter()
    result = asyncio.run(
        vision.recognize_pn(
            storage.signed_get(remote.key, expires_in=120),
            "image/jpeg",
            categories=categories,
        )
    )
    model_ms = (perf_counter() - model_started) * 1000
    candidates = _normalized_candidates(result)
    item_category, category_confidence = _normalized_categories(result)
    # persist_ms 口径：最终事务整段耗时（含 _live 行锁等待）减去 match_ms，
    # 覆盖行写入、_finish、inbox.audit 与事务提交；match_ms 只包匹配调用本身。
    match_ms = 0.0
    persist_started = perf_counter()
    with sessions.begin() as session:
        row, job = _live(session, claim)
        if row.status == "ready":
            match_started = perf_counter()
            matched = match_recognized_candidates(
                session,
                candidates,
                item_category=item_category,
                category_confidence=category_confidence,
            )
            match_ms = (perf_counter() - match_started) * 1000
            # 回退兼容：candidates 必须保持 JSON 数组——旧版按
            # list[RecognizedCandidate] 读取，外层 dict 会让收件箱列表校验
            # 失败。识别品类挂在每个候选元素上（所有元素一致），旧模型会忽略
            # 额外字段；无候选时品类无处可存，读取端按无品类处理。
            row.candidates = [
                {
                    **item.model_dump(mode="json"),
                    "item_category": item_category,
                    "category_confidence": category_confidence,
                }
                for item in matched
            ]
            row.recognition_status = "done"
            row.recognition_error = None
        # 模型等待期间行已不处于 ready：跳过匹配，match_ms 记 0.0，
        # persist_ms 仍照记整段事务。
        _finish(session, row, job)
        inbox.audit(session, row, None, "inbox.recognized", dict(candidates=len(candidates)))
    persist_ms = (perf_counter() - persist_started) * 1000 - match_ms
    # 只记录毫秒与计数，不含 URL、密钥或模型响应内容；category_count 是传给
    # 模型的品类列表长度（与同步接口 recognize.timing 同名字段）。
    logger.info(
        "inbox.recognize.timing kind=recognize cloud_ms=%.0f model_ms=%.0f match_ms=%.0f"
        " persist_ms=%.0f candidates=%d category_count=%d",
        cloud_ms,
        model_ms,
        match_ms,
        persist_ms,
        len(candidates),
        len(categories),
    )


def _archive(sessions, claim, cloud):
    row = _snapshot(sessions, claim)
    info = cloud.inspect(row.durable_key, row.content_type)
    _valid_info(row, info)
    with sessions.begin() as session:
        row, job = _live(session, claim)
        if row.status == "assigned":
            _finish(session, row, job)
            return
        if row.status != "assigning" or not row.target_pn_id:
            raise ObjectConflict("照片归档目标不存在")
        pn = lock_pn(session, row.target_pn_id)
        if row.image_id:
            image = session.get(Image, row.image_id, populate_existing=True)
            if image is None or image.pn_id != pn.id or image.sha256 != row.sha256:
                raise ObjectConflict("归档意图已变化")
        else:
            image, _ = reserve_remote_image(
                session,
                pn,
                info,
                actor_id=row.uploaded_by,
                source=row.source,
                original_filename=row.filename,
                is_defect=row.is_defect,
            )
            row.image_id = image.id
        target = image.oss_key
    row = _snapshot(sessions, claim)
    cloud.copy(
        row.durable_key,
        target,
        info.source_etag,
        sha256=row.sha256,
        content_type=row.content_type,
        expected_bytes=row.bytes,
    )
    with sessions.begin() as session:
        row, job = _live(session, claim)
        pn = lock_pn(session, row.target_pn_id)
        image = session.get(Image, row.image_id, populate_existing=True)
        if image is None or image.pn_id != pn.id or image.oss_key != target:
            raise ObjectConflict("图库归档意图已变化")
        # 归档意图之前的软删除可由明确重传恢复；之后的人为删除不能被迟到任务撤销。
        intent_at = job.created_at if row.assignment_key else row.created_at
        if image.status == "deleted" and image.deleted_at and image.deleted_at >= intent_at:
            raise ObjectConflict("图片在本次归档确认后被人工删除，请重新核对")
        promoted = image.status == "candidate"
        duplicate, restored = publish_remote_image(
            session,
            pn,
            image,
            actor_id=row.classified_by,
            promote_candidate=True,
            audit_detail=dict(inbox_id=str(row.id), uploaded_by=str(row.uploaded_by)),
        )
        row.status = "assigned"
        row.assigned_at = now_utc()
        _finish(session, row, job)
        inbox.audit(
            session,
            row,
            row.classified_by,
            "inbox.assigned",
            dict(
                pn_id=str(pn.id),
                image_id=str(image.id),
                duplicate=duplicate,
                restored=restored,
                promoted=promoted,
            ),
        )


def _fail(sessions, claim, error):
    with sessions.begin() as session:
        try:
            row, job = _live(session, claim)
        except LostLease:
            return
        if isinstance(error, CloudPaused):
            job.status = "waiting_cloud"
            job.attempts = max(0, job.attempts - 1)
            job.available_at = now_utc()
            job.error_code = "cloud_paused"
            job.error_message = str(error)
        else:
            terminal = (
                isinstance(
                    error, (ObjectNotFound, ObjectConflict, ImageValidationError, HTTPException)
                )
                or job.attempts >= MAX_ATTEMPTS
            )
            job.status = "failed" if terminal else "queued"
            job.available_at = now_utc() + timedelta(
                seconds=min(300, 5 * 2 ** min(job.attempts, 6))
            )
            job.error_code = (
                "source_missing"
                if isinstance(error, ObjectNotFound)
                else "invalid_image"
                if isinstance(error, ImageValidationError)
                else "conflict"
                if isinstance(error, (ObjectConflict, HTTPException))
                else "recognition_unavailable"
                if isinstance(error, VisionError)
                else "temporarily_unavailable"
            )
            job.error_message = (
                "源照片不存在；服务端尚未收妥时请重新选择原文件上传"
                if isinstance(error, ObjectNotFound)
                else "照片内容或归档状态不一致，请刷新后核对"
                if isinstance(error, (ObjectConflict, ImageValidationError, HTTPException))
                else str(error)
                if isinstance(error, VisionError)
                else "后台图片处理暂未完成；将自动重试，可在失败后主动重试"
            )
            if terminal:
                if claim.kind in {"receive", "archive"}:
                    row.status = "failed"
                elif claim.kind == "recognize":
                    row.recognition_status = "failed"
                    row.recognition_error = job.error_message
        job.lease_token = job.lease_until = None
        inbox.touch(row)


def recover_one(sessions, cloud, storage, *, vision=None, settings=None, kinds=ALL_KINDS):
    claim = _claim(sessions, kinds)
    if claim is None:
        return False
    try:
        if claim.kind == "receive":
            _receive(sessions, claim, cloud)
        elif claim.kind == "thumbnail":
            _thumbnail(sessions, claim, cloud)
        elif claim.kind == "archive":
            _archive(sessions, claim, cloud)
        else:
            if vision is None:
                from app.config import get_settings

                vision = create_vision(settings or get_settings())
            _recognize(sessions, claim, cloud, storage, vision)
    except LostLease:
        pass
    except Exception as error:
        _fail(sessions, claim, error)
    return True


class InboxPool:
    """独立2个收件处理槽和2个OCR槽，后台识别不阻塞图片接收/归档。

    只创建有界线程；领取在各线程内进行，未启动任务不提前占租约。
    close先停止领取再等待在途操作，崩溃由持久租约安全接续。
    同进程沙箱可注入同一MemoryStorage/FakeCloud与vision。
    """

    def __init__(self, sessions, cloud, storage, *, vision=None, settings=None):
        self.sessions, self.cloud, self.storage = sessions, cloud, storage
        self.vision, self.settings = vision, settings
        self.stopping = Event()
        self.threads = []

    def start(self):
        if self.threads:
            raise RuntimeError("InboxPool已经启动")
        for lane, kinds in (
            ("media", ("receive", "archive", "thumbnail")),
            ("ocr", ("recognize",)),
        ):
            for index in range(2):
                thread = Thread(target=self._run, args=(kinds,), name=f"inbox-{lane}-{index}")
                self.threads.append(thread)
                thread.start()
        return self

    def _run(self, kinds):
        while not self.stopping.is_set():
            try:
                worked = recover_one(
                    self.sessions,
                    self.cloud,
                    self.storage,
                    vision=self.vision,
                    settings=self.settings,
                    kinds=kinds,
                )
            except Exception as error:
                logger.warning("收件箱队列暂缓，异常类别=%s", type(error).__name__)
                worked = False
            if not worked:
                self.stopping.wait(0.5)

    def stop_claiming(self):
        self.stopping.set()

    def close(self):
        self.stop_claiming()
        for thread in self.threads:
            thread.join()
