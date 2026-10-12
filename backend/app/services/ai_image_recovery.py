"""恢复 reserve→copy/publish 中断的 AI 图片；只复用有据可查的字节，最多进入候选区。"""

from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, or_, select

from app.ai_image_recovery_models import AiImageRecovery
from app.models import PN, AgentJob, AgentRun, Image, PnMergeReservation, now_utc
from app.services.cloud_images import CloudImages, object_key
from app.services.cloud_service import CloudPaused
from app.services.image_processing import ImageValidationError
from app.services.registration import publish_remote_image
from app.services.storage import ObjectConflict, ObjectNotFound, Storage

MAX_ATTEMPTS = 3
LEASE_SECONDS = 600
RETRY_SECONDS = 60


class RecoveryRejected(Exception):
    def __init__(self, code, *, skipped=False):
        self.code, self.skipped = code, skipped


class LostLease(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    image_id: UUID
    pn_id: UUID
    token: UUID
    evidence: dict


def _image_snapshot(image):
    return {
        key: (
            value.isoformat()
            if hasattr(value, "isoformat")
            else str(value)
            if isinstance(value, UUID)
            else value
        )
        for key in (
            "pn_id",
            "file_no",
            "filename",
            "oss_key",
            "thumb_key",
            "sha256",
            "width",
            "height",
            "bytes",
            "content_type",
            "source",
            "source_url",
            "status",
            "sort_order",
            "is_defect",
            "has_foreign_watermark",
            "thumbnail_status",
            "uploaded_by",
            "updated_at",
            "deleted_at",
        )
        for value in (getattr(image, key),)
    }


def _pn_snapshot(pn):
    return {
        "pn_norm": pn.pn_norm,
        "updated_at": pn.updated_at.isoformat(),
        "ai_revision": pn.ai_revision,
        "gallery_revision": pn.gallery_revision,
    }


def _active_research(pn_id, now):
    return exists().where(
        AgentJob.pn_id == pn_id,
        AgentJob.kind == "research",
        AgentJob.status == "running",
        AgentJob.locked_until > now,
    )


def _step_chain(steps, reserve_index, staging_key, image, *, derived=False):
    """按同一run、同一staging_key串联；不能借另一张图或另一个网页的证据。"""
    prior = steps[:reserve_index]
    if any(
        not isinstance(step, dict)
        or not isinstance(step.get("input", {}), dict)
        or not isinstance(step.get("output", {}), dict)
        for step in prior
        if not isinstance(step, dict)
        or step.get("node") in {"import_image", "visual_check", "reserve_image", "clean_images"}
    ):
        raise RecoveryRejected("invalid_reservation_evidence")
    visuals = [
        step
        for step in prior
        if step.get("node") == "visual_check" and step.get("input", {}).get("key") == staging_key
    ]
    if not visuals:
        raise RecoveryRejected("missing_visual_evidence")
    visual = visuals[-1]
    if not isinstance(visual.get("output"), dict) and not visual.get("error"):
        raise RecoveryRejected("invalid_visual_evidence")
    imported = [
        step
        for step in prior
        if step.get("node") == "import_image"
        and step.get("output", {}).get("staging_key") == staging_key
    ]
    if imported:
        entry = imported[-1]
        if (
            not entry.get("input", {}).get("source_url")
            or entry["input"]["source_url"] != image.source_url
        ):
            raise RecoveryRejected("source_url_mismatch")
        if entry["input"].get("url") != steps[reserve_index].get("input", {}).get("url"):
            raise RecoveryRejected("image_url_mismatch")
        return {"import": entry, "visual": visual}
    if derived:
        raise RecoveryRejected("missing_import_evidence")
    # 修补派生图还必须回溯同一次run的原图；不会调用修补或外网抓取。
    clean = [
        step
        for step in prior
        if step.get("node") == "clean_images"
        and step.get("output", {}).get("target_key") == staging_key
    ]
    if not clean:
        raise RecoveryRejected("missing_import_evidence")
    origin = clean[-1].get("input", {}).get("original_image_id")
    for index, step in enumerate(prior):
        output = step.get("output", {})
        if step.get("node") == "reserve_image" and output.get("image_id") == origin:
            original = _step_chain(steps, index, output.get("staging_key"), image, derived=True)
            if step.get("input", {}).get("url") != steps[reserve_index].get("input", {}).get("url"):
                raise RecoveryRejected("image_url_mismatch")
            return {
                "clean": clean[-1],
                "original_reserve": step,
                "original": original,
                "visual": visual,
            }
    raise RecoveryRejected("missing_original_evidence")


def _evidence(session, pn, image):
    runs = session.scalars(
        select(AgentRun)
        .where(
            AgentRun.pn_id == pn.id,
            AgentRun.steps.contains(
                [{"node": "reserve_image", "output": {"image_id": str(image.id)}}]
            ),
        )
        .order_by(AgentRun.created_at, AgentRun.id)
    ).all()
    rejection = RecoveryRejected("missing_reservation_evidence")
    for run in runs:
        for index, step in enumerate(run.steps):
            if not isinstance(step, dict) or not isinstance(step.get("output", {}), dict):
                continue
            output = step.get("output", {})
            if step.get("node") != "reserve_image" or output.get("image_id") != str(image.id):
                continue
            try:
                if not isinstance(step.get("input"), dict):
                    raise RecoveryRejected("invalid_reservation_evidence")
                if (
                    output.get("sha256") != image.sha256
                    or output.get("target_key") != image.oss_key
                ):
                    raise RecoveryRejected("reservation_mismatch")
                source_key = object_key(output.get("staging_key"), (f"uploads/ai/{run.id}/",))
                object_key(image.oss_key, (f"img/{pn.id}/",))
                if image.oss_key != f"img/{pn.id}/{image.filename}" or not output.get(
                    "source_etag"
                ):
                    raise RecoveryRejected("reservation_mismatch")
                chain = _step_chain(run.steps, index, source_key, image)
                return deepcopy(
                    {
                        "run_id": str(run.id),
                        "reserve": step,
                        "chain": chain,
                        "image": _image_snapshot(image),
                        "pn": _pn_snapshot(pn),
                    }
                )
            except RecoveryRejected as error:
                rejection = error
            except (ImageValidationError, ValueError, TypeError):
                rejection = RecoveryRejected("invalid_reservation_evidence")
    raise rejection


def _run_result(session, row):
    if row.run_id is None:
        return
    run = session.get(AgentRun, row.run_id)
    if run is not None:
        outcomes = [
            item
            for item in run.result.get("image_recoveries", [])
            if item.get("image_id") != str(row.image_id)
        ]
        run.result = {
            **run.result,
            "image_recoveries": [
                *outcomes,
                {
                    "image_id": str(row.image_id),
                    "status": row.status,
                    "error_code": row.error_code,
                    "candidate_only": True,
                },
            ],
        }


def _outcome(session, row, status, error=None):
    row.status, row.error_code = status, error
    row.lease_token = row.locked_until = None
    row.completed_at = now_utc() if status in {"recovered", "failed", "skipped"} else None
    _run_result(session, row)


def _claim(sessions):
    now = now_utc()
    due = or_(
        AiImageRecovery.image_id.is_(None),
        and_(
            AiImageRecovery.status.in_(["pending", "waiting_cloud"]),
            AiImageRecovery.available_at <= now,
        ),
        and_(AiImageRecovery.status == "running", AiImageRecovery.locked_until <= now),
    )
    with sessions.begin() as session:
        candidates = session.execute(
            select(Image.id, Image.pn_id)
            .outerjoin(AiImageRecovery, AiImageRecovery.image_id == Image.id)
            .where(
                or_(
                    and_(Image.status == "processing", Image.source == "crawl"),
                    AiImageRecovery.status.in_(["pending", "waiting_cloud", "running"]),
                ),
                due,
                ~_active_research(Image.pn_id, now),
            )
            .order_by(Image.created_at, Image.id)
            .limit(50)
        ).all()
        for image_id, pn_id in candidates:
            # 所有写图库/研究领取共用PN锁；网络调用只在事务结束后执行。
            pn = session.scalar(select(PN).where(PN.id == pn_id).with_for_update(skip_locked=True))
            if pn is None or session.scalar(select(_active_research(pn_id, now))):
                continue
            other = session.scalar(
                select(AiImageRecovery.image_id)
                .where(
                    AiImageRecovery.pn_id == pn_id,
                    AiImageRecovery.image_id != image_id,
                    AiImageRecovery.status == "running",
                    AiImageRecovery.locked_until > now,
                )
                .limit(1)
            )
            if other:
                continue
            image = session.scalar(select(Image).where(Image.id == image_id).with_for_update())
            if image is None:
                continue
            row = session.scalar(
                select(AiImageRecovery)
                .where(AiImageRecovery.image_id == image_id)
                .with_for_update()
            )
            if row is None:
                if image.status != "processing" or image.source != "crawl":
                    continue
                row = AiImageRecovery(image_id=image_id, pn_id=pn_id, attempts=0)
                session.add(row)
            elif (
                row.status not in {"pending", "waiting_cloud", "running"}
                or (row.locked_until and row.locked_until > now)
                or (row.status in {"pending", "waiting_cloud"} and row.available_at > now)
            ):
                continue
            if image.status != "processing" or image.source != "crawl":
                _outcome(session, row, "skipped", "image_no_longer_pending")
                return True
            if not pn.catalog_active or pn.merged_into_id or session.get(PnMergeReservation, pn_id):
                _outcome(session, row, "skipped", "pn_unwritable")
                return True
            if row.attempts >= MAX_ATTEMPTS:
                _outcome(session, row, "failed", "retry_exhausted")
                return True
            try:
                current = _evidence(session, pn, image)
                if row.evidence and row.evidence != current:
                    raise RecoveryRejected("record_changed", skipped=True)
                row.evidence = current
                row.run_id = UUID(current["run_id"])
            except RecoveryRejected as error:
                _outcome(session, row, "skipped" if error.skipped else "failed", error.code)
                return True
            row.attempts += 1
            row.status, row.error_code = "running", None
            row.lease_token = uuid4()
            row.locked_until = now + timedelta(seconds=LEASE_SECONDS)
            session.flush()
            _run_result(session, row)
            return Claim(image_id, pn_id, row.lease_token, deepcopy(row.evidence))
    return None


def _owned(session, claim):
    pn = session.scalar(select(PN).where(PN.id == claim.pn_id).with_for_update())
    image = session.scalar(select(Image).where(Image.id == claim.image_id).with_for_update())
    row = session.scalar(
        select(AiImageRecovery).where(AiImageRecovery.image_id == claim.image_id).with_for_update()
    )
    if (
        row is None
        or row.status != "running"
        or row.lease_token != claim.token
        or not row.locked_until
        or row.locked_until <= now_utc()
    ):
        raise LostLease()
    if (
        pn is None
        or image is None
        or _pn_snapshot(pn) != claim.evidence["pn"]
        or _image_snapshot(image) != claim.evidence["image"]
    ):
        raise RecoveryRejected("record_changed", skipped=True)
    if not pn.catalog_active or pn.merged_into_id or session.get(PnMergeReservation, pn.id):
        raise RecoveryRejected("pn_unwritable", skipped=True)
    if session.scalar(select(_active_research(pn.id, now_utc()))):
        raise LostLease()
    if _evidence(session, pn, image) != claim.evidence:
        raise RecoveryRejected("evidence_changed")
    return pn, image, row


def _renew(sessions, claim):
    with sessions.begin() as session:
        _, _, row = _owned(session, claim)
        row.locked_until = now_utc() + timedelta(seconds=LEASE_SECONDS)


def _metadata(meta, expected, *, etag=None, require_hash=False):
    if (
        meta.size_bytes != expected["bytes"]
        or meta.content_type != expected["content_type"]
        or (etag is not None and meta.etag != etag)
        or (meta.sha256 is not None and meta.sha256 != expected["sha256"])
        or (require_hash and meta.sha256 != expected["sha256"])
    ):
        raise RecoveryRejected("object_metadata_mismatch")


def _decoded(info, expected, *, etag=None):
    if any(
        getattr(info, key) != expected[key]
        for key in ("sha256", "bytes", "width", "height", "content_type")
    ) or (etag is not None and info.source_etag != etag):
        raise RecoveryRejected("decoded_image_mismatch")


def _head(storage, key):
    try:
        return storage.head(key)
    except ObjectNotFound:
        return None


def _recover(sessions, cloud, storage, claim):
    expected = claim.evidence["image"]
    reservation = claim.evidence["reserve"]["output"]
    source, target, etag = (
        reservation["staging_key"],
        expected["oss_key"],
        reservation["source_etag"],
    )
    _renew(sessions, claim)
    source_meta, target_meta = _head(storage, source), _head(storage, target)
    if source_meta is not None:
        _metadata(source_meta, expected, etag=etag)
    if target_meta is None:
        if source_meta is None:
            raise RecoveryRejected("original_bytes_missing")
        _renew(sessions, claim)
        info = cloud.inspect(source, expected["content_type"])
        _decoded(info, expected, etag=etag)
        _renew(sessions, claim)
        cloud.copy(
            source,
            target,
            etag,
            sha256=expected["sha256"],
            content_type=expected["content_type"],
            expected_bytes=expected["bytes"],
        )
        target_meta = storage.head(target)
    _metadata(target_meta, expected, require_hash=True)
    _renew(sessions, claim)
    info = cloud.inspect(target, expected["content_type"])
    _decoded(info, expected, etag=target_meta.etag)
    _metadata(storage.head(target), expected, etag=info.source_etag, require_hash=True)
    with sessions.begin() as session:
        pn, image, row = _owned(session, claim)
        chain = claim.evidence["chain"]
        original_watermark = chain.get("import", {}).get("input", {}).get("has_foreign_watermark")
        visual_watermark = chain["visual"].get("output", {}).get("has_foreign_watermark")
        image.has_foreign_watermark = (
            image.has_foreign_watermark or original_watermark is True or visual_watermark is True
        )
        publish_remote_image(
            session,
            pn,
            image,
            actor_id=None,
            status="candidate",
            allow_restore=False,
            audit_detail={
                "recovered_reservation": True,
                "agent_run_id": str(row.run_id),
                "candidate_only": True,
                "original_bytes_verified": True,
            },
        )
        _outcome(session, row, "recovered")


def recover_one(sessions, cloud: CloudImages, storage: Storage) -> bool:
    """领取一个预留；True表示已处理/记录，False表示无可领取项。不会重新抓图。"""
    claim = _claim(sessions)
    if claim is None:
        return False
    if claim is True:
        return True
    try:
        _recover(sessions, cloud, storage, claim)
        return True
    except CloudPaused:
        status, code, refund = "waiting_cloud", "cloud_paused", True
    except RecoveryRejected as error:
        status, code, refund = "skipped" if error.skipped else "failed", error.code, False
    except (ObjectConflict, ImageValidationError):
        status, code, refund = "failed", "original_bytes_invalid", False
    except LostLease:
        status, code, refund = "pending", "lease_lost", False
    except Exception:
        # 原始异常可能带URL/鉴权信息，数据库只记录固定安全错误码。
        status, code, refund = "pending", "cloud_operation_failed", False
    with sessions.begin() as session:
        row = session.scalar(
            select(AiImageRecovery)
            .where(AiImageRecovery.image_id == claim.image_id)
            .with_for_update()
        )
        if row is not None and row.status == "running" and row.lease_token == claim.token:
            if refund:
                row.attempts = max(0, row.attempts - 1)
            if status == "pending" and row.attempts >= MAX_ATTEMPTS:
                status = "failed"
            row.available_at = now_utc() + timedelta(seconds=RETRY_SECONDS)
            _outcome(session, row, status, code)
    return True


RECOVERY_MESSAGES = {
    "missing_visual_evidence": "缺少原图复核记录，请人工核查。",
    "invalid_visual_evidence": "原图复核记录不完整，请人工核查。",
    "source_url_mismatch": "图片来源记录不一致，已停止自动恢复。",
    "image_url_mismatch": "图片与原任务记录不一致，已停止自动恢复。",
    "missing_import_evidence": "缺少原始抓图记录，请人工核查。",
    "missing_original_evidence": "缺少派生图对应的原图记录，请人工核查。",
    "missing_reservation_evidence": "缺少原图预留记录，请人工核查。",
    "reservation_mismatch": "图片预留信息不一致，已停止自动恢复。",
    "invalid_reservation_evidence": "原图预留记录不完整，请人工核查。",
    "record_changed": "图片或 PN 已被修改，已停止自动恢复。",
    "evidence_changed": "原任务记录已变化，已停止自动恢复。",
    "pn_unwritable": "PN 已停用或正在合并，已停止自动恢复。",
    "retry_exhausted": "自动恢复已达到重试上限，请人工核查。",
    "image_no_longer_pending": "图片已由其他操作处理，已停止自动恢复。",
    "object_metadata_mismatch": "原图校验信息不一致，已停止自动恢复。",
    "decoded_image_mismatch": "原图内容校验不一致，已停止自动恢复。",
    "original_bytes_missing": "原图文件不再可用，请重新上传或人工核查。",
    "cloud_paused": "云图片服务已暂停，恢复后会自动继续。",
    "original_bytes_invalid": "原图文件无法通过校验，请人工核查。",
    "lease_lost": "前次恢复处理中断，稍后重新核对原图。",
    "cloud_operation_failed": "云图片处理暂未完成，稍后自动重试。",
    "recovery_failed": "原图恢复未完成，请人工核查。",
}


def public_recovery_status(row: AiImageRecovery) -> dict:
    """只返回有限状态和固定文案；不透传证据、对象键或未知错误字符串。"""
    status = {"recovered": "done", "waiting_cloud": "pending"}.get(row.status, row.status)
    code = (
        row.error_code
        if row.error_code in RECOVERY_MESSAGES
        else "recovery_failed"
        if row.error_code
        else None
    )
    message = {
        "pending": "等待恢复原图。",
        "running": "正在核对并恢复原图。",
        "done": "原图已恢复到候选区，待人工确认。",
        "failed": "原图恢复未完成，请人工核查。",
        "skipped": "图片或 PN 已变化，已停止自动恢复。",
    }[status]
    if code:
        message = RECOVERY_MESSAGES[code]
    if (
        status == "failed"
        and row.attempts >= MAX_ATTEMPTS
        and code in {"lease_lost", "cloud_operation_failed"}
    ):
        message = RECOVERY_MESSAGES["retry_exhausted"]
    return {
        "image_id": row.image_id,
        "status": status,
        "attempts": row.attempts,
        "error_code": code,
        "message": message,
        "updated_at": row.updated_at,
    }
