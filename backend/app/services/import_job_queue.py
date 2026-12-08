"""通用 Excel 批量导入的持久清单、租约与逐文件检查点。"""
import asyncio
import logging
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.orm import Session

from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY, IMPORT_SOURCE_GC_LOCK_KEY, get_settings
from app.db import SessionLocal
from app.etl import expense_void, loader, pipeline
from app.etl.reader import ReaderError
from app.services import inventory, maintenance_cost, master_data, profit
from app.models.system import SysImportBatch, SysImportJob, SysImportJobFile
from app.services.maintenance_project_identity import (
    XSDD_SINGLE_OWNER_PUBLIC_MESSAGE, is_xsdd_single_owner_violation,
)


INTERNAL_IMPORT_ERROR = "系统处理异常，请联系管理员查看服务端日志"
IMPORT_CONFLICT_ERROR = "导入期间数据归属发生并发变化，本次已整体回滚，请重试"

_NOTE_MAX = 4000
_log = logging.getLogger(__name__)


def stage_files(db: Session, job: SysImportJob, files: list[tuple[str, str]], fingerprints: dict[str, str]) -> None:
    """在返回 job_id 前将所有原件和对应的预演指纹固定下来。归档与回收共用锁。"""
    db.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": IMPORT_SOURCE_GC_LOCK_KEY})
    db.flush()
    for position, (path, filename) in enumerate(files, start=1):
        digest = pipeline.sha256_file(path)
        pipeline._archive(path, digest)
        db.add(SysImportJobFile(job_id=job.id, position=position, filename=filename, file_hash=digest,
                                expected_void_fingerprint=fingerprints.get(path)))


@dataclass(frozen=True)
class Claim:
    job_id: int
    token: str
    position: int | None


def claim_step(job_id: int | None = None) -> Claim | None:
    with SessionLocal.begin() as db:
        query = select(SysImportJob).where(
            SysImportJob.status == "processing",
            select(SysImportJobFile.job_id).where(SysImportJobFile.job_id == SysImportJob.id).exists(),
            or_(SysImportJob.lease_until.is_(None), SysImportJob.lease_until <= func.now()),
        )
        if job_id is not None:
            query = query.where(SysImportJob.id == job_id)
        job = db.scalar(query.order_by(SysImportJob.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        item = db.scalar(select(SysImportJobFile).where(
            SysImportJobFile.job_id == job.id, SysImportJobFile.status.in_(("pending", "processing")),
        ).order_by(SysImportJobFile.position).limit(1))
        token = uuid4().hex
        job.lease_token = token
        job.lease_until = func.now() + timedelta(seconds=60)
        if item is not None:
            item.status = "processing"
        return Claim(job.id, token, item.position if item else None)


def execute_step(claim: Claim) -> None:
    # 行锁覆盖整个文件事务。慢文件可以超过租期；竞争 worker 会跳过仍持锁的行。
    # 进程退出时 PG 同时回滚业务写入和检查点，并释放锁；过期 token 无法再提交。
    with SessionLocal.begin() as db:
        job = db.scalar(select(SysImportJob).where(
            SysImportJob.id == claim.job_id, SysImportJob.lease_token == claim.token,
            SysImportJob.status == "processing",
        ).with_for_update())
        if job is None:
            return
        if claim.position is None:
            _finish_import_job(db, job)
        else:
            file = db.get(SysImportJobFile, (job.id, claim.position))
            _apply_job_file(db, job, file)
            if file.status == "done":
                job.done_files += 1
            else:
                job.error_files += 1
        job.lease_token = None
        job.lease_until = None


def recompute_imported_maintenance(db: Session, file_type: str) -> dict | None:
    """在源事实提交前完成维保成本派生，避免新事实/旧成本的可见窗口。"""
    if file_type not in ("purchase", "sales", "maintenance"):
        return None
    return maintenance_cost.recompute(db, commit=False)


def _short_err(exc: Exception) -> str:
    """作业 note 只存固定业务文案；完整异常仅进服务端日志。

    psycopg/SQLAlchemy 的首行也可能包含表名、SQL 或参数，因此不能截断后返回客户端。
    """
    _ = exc
    return INTERNAL_IMPORT_ERROR


def _xsdd_mount_job_note(filename: str, report: dict | None) -> str | None:
    """上传人在作业说明里能看到改挂了哪些需求单，以及哪些行没导入。"""
    report = report or {}
    rows = list(report.get("xsdd_reassignments") or [])
    conflicts = int(report.get("xsdd_project_conflicts") or 0)
    write_failures = int(report.get("row_write_failures") or 0)
    if not rows and not conflicts and not write_failures:
        return None
    parts: list[str] = []
    if rows:
        shown = []
        for row in rows[:8]:
            old_project = row.get("old_project_name") or row.get("old_project_id") or "未挂项目"
            new_project = row.get("new_project_name") or row.get("new_project_id") or ""
            shown.append(
                f"{row.get('order_no') or row.get('raw_order_id')}："
                f"销售单 {row.get('old_xsdd') or '（空）'}（{old_project}）"
                f"改为 {row.get('new_xsdd') or '（空）'}（{new_project}）"
            )
        extra = f"；另有 {len(rows) - 8} 张" if len(rows) > 8 else ""
        parts.append(
            f"已按上传需求单改挂 {len(rows)} 张到销售单所属项目："
            + "；".join(shown)
            + extra
        )
    if conflicts:
        parts.append(f"{conflicts} 行因销售单同时归属多个项目未导入，详见批次错误明细")
    if write_failures:
        parts.append(f"{write_failures} 行写入失败未导入，同文件其余行已继续处理，详见批次错误明细")
    return f"{filename}：" + "。".join(parts)


def _apply_job_file(db: Session, job: SysImportJob, file: SysImportJobFile) -> None:
    name = file.filename
    path = str(Path(get_settings().raw_file_dir) / f"{file.file_hash}.xlsx")
    try:
        with db.begin_nested():
            try:
                batch = pipeline.run_import(
                    db, path, name, uploaded_by=job.created_by, mode=job.mode, import_job_id=job.id,
                    auto_assign_maintenance_projects=True,
                    expected_file_hash=file.file_hash, expected_void_fingerprint=file.expected_void_fingerprint,
                    require_void_preview=True,
                )
            except (ReaderError, expense_void.VoidPlanDrift) as exc:
                # run_import 已建立失败批次，保留该审计和对应检查点。
                file.status = "failed"
                file.batch_id = db.scalar(select(SysImportBatch.id).where(
                    SysImportBatch.import_job_id == job.id, SysImportBatch.filename == name,
                    SysImportBatch.file_hash == file.file_hash, SysImportBatch.status == "failed",
                ).order_by(SysImportBatch.id.desc()).limit(1))
                reason = "预演失效" if isinstance(exc, expense_void.VoidPlanDrift) else "解析失败"
                file.note = f"{reason}：{name}（{str(exc)[:300]}）"
                return
            recompute_imported_maintenance(db, batch.file_type)
            file.batch_id = batch.id
            file.status = "done"
            file.note = _xsdd_mount_job_note(name, batch.report_json)
            return
    except pipeline.DuplicateFileError as exc:
        file.note = f"重复跳过：{name}（已导入 batch {exc.batch_id}）"
    except (loader.ImportConcurrencyConflict, maintenance_cost.WorkbookInvalidationConflictError):
        file.note = f"并发冲突：{name}（{IMPORT_CONFLICT_ERROR}）"
    except loader.ImportIntegrityError as exc:
        file.note = f"完整性失败：{name}（{str(exc)[:300]}）"
    except (OperationalError, InterfaceError):
        # 连接故障时可能无法确知提交状态，交给数据库检查点及过期租约恢复。
        raise
    except Exception as exc:
        _log.exception("import job=%s file=%s failed", job.id, name)
        if is_xsdd_single_owner_violation(exc):
            file.note = f"销售单归属冲突：{name}（{XSDD_SINGLE_OWNER_PUBLIC_MESSAGE}）"
        else:
            file.note = f"导入异常：{name}（{_short_err(exc)}）"
    file.status = "failed"


def _finish_import_job(db: Session, job: SysImportJob) -> None:
    types = set(db.scalars(select(SysImportBatch.file_type).join(
        SysImportJobFile, SysImportJobFile.batch_id == SysImportBatch.id,
    ).where(SysImportJobFile.job_id == job.id, SysImportJobFile.status == "done").distinct()))
    notes = list(db.scalars(select(SysImportJobFile.note).where(
        SysImportJobFile.job_id == job.id, SysImportJobFile.note.is_not(None),
    ).order_by(SysImportJobFile.position)))
    job.status = "done" if job.error_files == 0 else ("partial" if job.done_files else "failed")
    try:
        # 同治理重算共享锁，在读取业务事实之前取得。派生结果与作业终态一起提交。
        with db.begin_nested():
            db.execute(select(func.pg_advisory_xact_lock(DATA_CHANGE_ADVISORY_LOCK_KEY)))
            if types & {"purchase", "sales"}:
                profit.recompute(db, commit=False)
            if types & {"purchase", "inventory"}:
                inventory.backfill_costs(db, commit=False)
            master_data.refresh(db, commit=False)
    except (OperationalError, InterfaceError):
        raise
    except Exception:
        _log.exception("batch import job=%s final refresh failed", job.id)
        notes.append("导入后派生数据刷新失败，请联系管理员重新计算利润、库存成本及主数据")
        job.status = "partial" if job.done_files else "failed"
    job.note = "；".join(notes)[:_NOTE_MAX] or None
    job.finished_at = func.now()


def run_next_import_step(job_id: int | None = None) -> bool:
    claim = claim_step(job_id)
    if claim is None:
        return False
    execute_step(claim)
    return True


_import_work_available = threading.Event()


def notify_import_worker() -> None:
    _import_work_available.set()


class BatchImportWorker:
    """每个 API 实例一个工作线程；同数据库的其它实例通过租约协调。"""

    def __init__(self):
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="batch-import")

    async def start(self) -> None:
        self._thread.start()

    async def close(self) -> None:
        self._stopped.set()
        notify_import_worker()
        await asyncio.to_thread(self._thread.join)

    def _run(self) -> None:
        while not self._stopped.is_set():
            _import_work_available.clear()
            try:
                if run_next_import_step():
                    continue
            except Exception:
                _log.exception("batch import worker step interrupted")
            _import_work_available.wait(timeout=5)
