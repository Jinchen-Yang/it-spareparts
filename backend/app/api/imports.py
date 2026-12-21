"""导入相关 API（§9）：单文件上传、批量后台作业、批次/作业列表与详情。"""
import csv
import logging
import os
import tempfile

import time
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import desc, func, select, update
from sqlalchemy.exc import DBAPIError, DataError
from sqlalchemy.orm import Session

from app import permissions
from app.auth import current_identity, current_role
from app.config import MAX_IMPORT_FILES, MAX_UPLOAD_MB, get_settings
from app.db import SessionLocal, get_db
from app.security import (
    apply_field_visibility,
    UserContext,
    apply_profit_recompute_visibility,
    get_current_user_context,
    record_access_log,
    require_page,
)
from app.services import inventory, maintenance_cost, master_data, profit
from app.services.maintenance_project_identity import (
    XSDD_SINGLE_OWNER_PUBLIC_MESSAGE,
    is_xsdd_single_owner_violation,
)
from app.etl import expense_void, loader, pipeline, precheck as import_precheck
from app.services import import_job_queue, import_void_preview
from app.services.import_job_queue import notify_import_worker
from app.services import warehouse_analytics_import
from app.services.import_safety import UploadSafetyError
from app.etl.reader import ReaderError
from app.etl.transform import SOFT_ERROR_TYPES
from app.models.system import SysImportBatch, SysImportError, SysImportJob, SysImportJobFile, SysUser

router = APIRouter(
    prefix="/import",
    tags=["import"],
    dependencies=[Depends(current_role), Depends(require_page("page_import"))],
)
_log = logging.getLogger("imports")

_PROFIT_REFRESH_ERROR = "利润重算失败，请到利润页手动重算"
_IMPORT_INTEGRITY_ERROR = "导入数据无法通过费用归属完整性校验，本次已整体回滚，请先修正数据"
# Starlette 0.37.2 只有旧名称、新版又会对旧名称发弃用警告；数值 413 是稳定 HTTP 契约。
_HTTP_REQUEST_ENTITY_TOO_LARGE = 413


def _public_import_report(report: dict | None) -> dict | None:
    """Source membership is private import evidence, never an API payload."""
    if report is None:
        return None
    return {key: value for key, value in report.items() if not key.startswith("_")}


def _enforce_import_file_limit(files: list[UploadFile]) -> None:
    if len(files) > MAX_IMPORT_FILES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"一次最多导入 {MAX_IMPORT_FILES} 个文件，请分批处理")


def _safe_csv_cell(value: object) -> object:
    if isinstance(value, str):
        content = value.lstrip()
        if content and content[0] in "=+-@":
            return "'" + value
    return value


class _DeletingFileResponse(FileResponse):
    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            except Exception:
                _log.warning("Failed to remove response temporary file", exc_info=True)


def _save_upload_to_temp(file: UploadFile, name: str) -> str:
    """落临时 .xlsx 并校验扩展名/大小。返回临时路径；非法抛 HTTPException（调用方负责清理已落文件）。"""
    if not name.lower().endswith(".xlsx"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"仅支持 .xlsx；若为 .xls 请另存为 .xlsx 后再上传：{name}")
    limit = MAX_UPLOAD_MB * 1024 * 1024
    fd, tmp = tempfile.mkstemp(suffix=".xlsx")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := file.file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(_HTTP_REQUEST_ENTITY_TOO_LARGE,
                                        f"{name} 超过 {MAX_UPLOAD_MB}MB 上限")
                out.write(chunk)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return tmp


def _post_import_refresh(
    db: Session,
    did_purchase_sales: bool,
    did_purchase_inventory: bool,
) -> dict | None:
    """非原子派生刷新：利润、库存与主数据。

    维保成本不得在这里接回：它必须在源事实 commit 前由
    ``import_job_queue.recompute_imported_maintenance`` 完成。
    """
    recompute_stats = None
    if did_purchase_sales:
        try:
            recompute_stats = profit.recompute(db)
        except Exception:  # noqa: BLE001
            _log.exception("post-import profit recompute failed")
            db.rollback()
            recompute_stats = {"error": _PROFIT_REFRESH_ERROR}
    if did_purchase_inventory:
        try:
            inventory.backfill_costs(db)
        except Exception:  # noqa: BLE001
            _log.exception("post-import inventory cost backfill failed")
            db.rollback()
    try:
        master_data.refresh(db)
    except Exception:  # noqa: BLE001
        _log.exception("post-import master data refresh failed")
        db.rollback()
    return recompute_stats


def _prefer_maintenance_recompute_stats(
    maintenance_stats: dict | None,
    post_stats: dict | None,
) -> dict | None:
    """保持既有响应口径：有维保重算时返回其统计，同时保留后置刷新错误。"""
    if maintenance_stats is None:
        return post_stats
    result = dict(maintenance_stats)
    if isinstance(post_stats, dict) and post_stats.get("error"):
        result["error"] = post_stats["error"]
    return result



def _hmac_key() -> bytes:
    key = get_settings().secret_key.encode("utf-8")
    if len(key) < 16:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "服务端预演签名密钥配置无效")
    return key


def _verify_preview_tokens(tokens: list[str], mode: str) -> list[dict]:
    """令牌存在但不合法 ⇒ 409，绝不静默按无令牌路径走。"""
    payloads = []
    for token in tokens:
        if not token:
            continue
        try:
            payloads.append(import_void_preview.verify(
                token, hmac_key=_hmac_key(), now=int(time.time()), mode=mode))
        except import_void_preview.VoidPreviewTokenError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc),
                                headers={"X-Error-Code": exc.code}) from exc
    return payloads


def _fingerprints_by_file(payloads: list[dict], saved: list[tuple[str, str]]) -> dict[str, str]:
    """按实际收到文件的 sha256 命中令牌：预演过的文件在提交前被改过 ⇒ 令牌对不上任何文件 ⇒ 409。"""
    if not payloads:
        return {}          # 没有令牌就不算 hash：跳过模式/无报销页的批次零额外成本
    by_hash = {p["file_hash"]: p["fingerprint"] for p in payloads}
    hashes = {tmp: pipeline.sha256_file(tmp) for tmp, _ in saved}
    unmatched = set(by_hash) - set(hashes.values())
    if unmatched:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "预演的文件与本次提交的文件不一致（预演后文件被修改或换了文件），请重新预演",
            headers={"X-Error-Code": "void_preview_mismatch"})
    return {tmp: by_hash[h] for tmp, h in hashes.items() if h in by_hash}


@router.post("/upload")
def upload(
    file: UploadFile = File(...),
    mode: str = Query("skip"),    # skip(默认,跳过已存在) | upsert(更新已存在,修复数据)
    preview_token: str | None = Form(None),   # 作废预演令牌（修复模式单合同报销页必需）
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    mode = mode if mode in ("skip", "upsert") else "skip"
    name = file.filename or "upload.xlsx"
    record_access_log(ctx, "upload", "import", {"filename": name, "mode": mode})
    payloads = _verify_preview_tokens([preview_token] if preview_token else [], mode)
    tmp = _save_upload_to_temp(file, name)
    try:
        maintenance_recompute_stats = None
        expected_fp = _fingerprints_by_file(payloads, [(tmp, name)]).get(tmp)
        try:
            # 审计：登录身份(token sub，RBAC 开启时即用户名)落 batch.uploaded_by → 每条数据可追溯到人。
            batch = pipeline.run_import(
                db,
                tmp,
                name,
                uploaded_by=ctx.user_id,
                mode=mode,
                auto_assign_maintenance_projects=True,
                expected_void_fingerprint=expected_fp,
                require_void_preview=True,
            )
            try:
                maintenance_recompute_stats = import_job_queue.recompute_imported_maintenance(
                    db, batch.file_type,
                )
                if maintenance_recompute_stats is not None:
                    batch.report_json = {
                        **(batch.report_json or {}),
                        "maintenance_recompute": maintenance_recompute_stats,
                    }
            except maintenance_cost.MaintenanceCostRecomputeBusy as exc:
                db.rollback()
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "维保项目成本重算进行中，本次导入已整体回滚，请稍后重试",
                    headers={"Retry-After": "5"},
                ) from exc
            except maintenance_cost.WorkbookInvalidationConflictError as exc:
                db.rollback()
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    import_job_queue.IMPORT_CONFLICT_ERROR,
                    headers={
                        "Retry-After": "5",
                        "X-Error-Code": "import_concurrency_conflict",
                    },
                ) from exc
            except Exception as exc:  # noqa: BLE001 — 对外只返回固定业务文案
                db.rollback()
                _log.exception("maintenance recompute failed before import commit")
                raise HTTPException(
                    status.HTTP_500_INTERNAL_SERVER_ERROR,
                    "维保项目成本重算失败，本次导入已整体回滚",
                ) from exc
            db.commit()
        except pipeline.DuplicateFileError as exc:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"该文件已成功导入（batch {exc.batch_id}）") from exc
        except loader.ImportConcurrencyConflict as exc:
            db.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                import_job_queue.IMPORT_CONFLICT_ERROR,
                headers={
                    "Retry-After": "5",
                    "X-Error-Code": "import_concurrency_conflict",
                },
            ) from exc
        except loader.ImportIntegrityError as exc:
            db.rollback()
            # 对外保持固定业务文案（稳定失败契约，test_import_precheck_v2 钉住）；冲突对
            # （单号#序号 / 项目 / 两把键 / 原因）走结构化日志与批量作业 notes，不再无痕。
            _log.warning("single upload integrity failure: file=%s: %s", name, exc)
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                _IMPORT_INTEGRITY_ERROR,
                headers={"X-Error-Code": "import_integrity_error"},
            ) from exc
        except pipeline.ArchiveError as exc:
            db.rollback()
            _log.exception("raw archive failed")
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR, import_job_queue.INTERNAL_IMPORT_ERROR
            ) from exc
        except expense_void.VoidPlanDrift as exc:
            db.commit()  # failed batch 已记录（任何写入之前中止，只有留痕）
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc),
                                headers={"X-Error-Code": exc.code}) from exc
        except ReaderError as exc:
            db.commit()  # failed batch 已记录
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc),
                                headers={"X-Error-Code": exc.code}) from exc
        except DataError as exc:
            # 字段超长/超限等 DB 数据错误：回滚整批，回干净 422 而非裸 500（审计 2026-06-28 I-4）。
            db.rollback()
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "文件中存在超出字段范围的数据（如金额过大或文本过长），整批未导入，请修正后重试。"
            ) from exc
        except DBAPIError as exc:
            if not is_xsdd_single_owner_violation(exc):
                raise
            db.rollback()
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                XSDD_SINGLE_OWNER_PUBLIC_MESSAGE,
                headers={"X-Error-Code": "xsdd_single_owner"},
            ) from exc
        post_recompute_stats = _post_import_refresh(
            db, batch.file_type in ("purchase", "sales"),
            batch.file_type in ("purchase", "inventory"),
        )
        recompute_stats = _prefer_maintenance_recompute_stats(
            maintenance_recompute_stats,
            post_recompute_stats,
        )
        return {"batch_id": batch.id, "file_type": batch.file_type,
                "status": batch.status, "report": _public_import_report(batch.report_json),
                # recompute 保留旧兼容口径；两个显式命名字段避免调用方再猜
                # “这是利润重算还是维保成本重算”。
                "recompute": apply_profit_recompute_visibility(recompute_stats, ctx),
                "profit_recompute": apply_profit_recompute_visibility(
                    post_recompute_stats, ctx,
                ),
                "maintenance_recompute": apply_profit_recompute_visibility(
                    maintenance_recompute_stats, ctx,
                )}
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


@router.post("/precheck")
def precheck(
    files: list[UploadFile] = File(...),
    mode: str = Query("skip"),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """导入前预检（不导入、不建批次）：返回选表结果、风险等级与 v1 兼容字段。"""
    _enforce_import_file_limit(files)
    mode = mode if mode in ("skip", "upsert") else "skip"
    upsert_budget = import_precheck.new_upsert_budget()   # 每请求预算，跨文件累计
    results_with_hashes: list[tuple[dict, str | None]] = []
    for f in files:
        name = f.filename or "upload.xlsx"
        try:
            tmp = _save_upload_to_temp(f, name)
        except HTTPException as exc:
            code = (
                "file_too_large"
                if exc.status_code == _HTTP_REQUEST_ENTITY_TOO_LARGE
                else "invalid_file"
            )
            result = import_precheck.failed_file_result(name, code, str(exc.detail))
            results_with_hashes.append((result, None))
            continue
        try:
            file_hash = pipeline.sha256_file(tmp)
            try:
                result = import_precheck.inspect_file(tmp, name, mode=mode,
                                                      budget=upsert_budget)
            except ReaderError as exc:
                result = import_precheck.failed_file_result(name, exc.code, str(exc))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        results_with_hashes.append((result, file_hash))

    matches = pipeline.successful_batch_ids_by_hash(
        db, {file_hash for _, file_hash in results_with_hashes if file_hash is not None})
    import_precheck.apply_exact_success_matches(results_with_hashes, matches, mode)
    return import_precheck.response([result for result, _ in results_with_hashes], mode)


_UNSAFE_LEGACY_NOTE_MARKERS = (
    "traceback (most recent call last)",
    "sqlalchemy.",
    "psycopg.",
    "[sql:",
    "[parameters:",
)


def _public_job_note(note: str | None) -> str | None:
    """清理导入作业对外 note，兼容旧版本已落库的完整数据库异常。

    v1.14.1 已保证新作业只写固定业务文案，但放宽导入页权限后，历史记录也会被
    非管理员读取。旧 note 一旦包含驱动名、SQL 或参数，整条降级为固定文案；数据库
    原值不改，仍供服务端审计使用。安全的重复/解析提示保持原样。
    """
    if not note:
        return note
    lowered = note.casefold()
    if any(marker in lowered for marker in _UNSAFE_LEGACY_NOTE_MARKERS):
        return import_job_queue.INTERNAL_IMPORT_ERROR
    return note


@router.post("/expense-void-preview")
def expense_void_preview(
    file: UploadFile = File(...),
    mode: str = Query("upsert"),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """导入前作废预演（单文件、纯读、不建批次）：修复模式下这一批会作废哪些旧报销行、
    多少钱；status=ready 时附带把 文件 sha256 + 作废指纹 + 合同 绑在一起的令牌，提交
    时必须带上，loader 装载期复核（见 app/etl/expense_void.py）。"""
    mode = mode if mode in ("skip", "upsert") else "skip"
    name = file.filename or "upload.xlsx"
    record_access_log(ctx, "expense_void_preview", "import", {"filename": name, "mode": mode})
    tmp = _save_upload_to_temp(file, name)
    try:
        file_hash = pipeline.sha256_file(tmp)
        try:
            payload = pipeline.preview_expense_void(db, tmp, mode=mode)
        except ReaderError as exc:
            payload = {"status": "unreadable", "code": exc.code, "error": str(exc)}
        finally:
            db.rollback()   # 纯读；不留任何事务状态
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    payload = {"filename": name, "file_hash": file_hash, "mode": mode, **payload}
    if payload["status"] == "ready":
        payload["preview_token"] = import_void_preview.issue(
            file_hash=file_hash, mode=mode, fingerprint=payload["fingerprint"],
            contract=payload.get("contract"), issued_at=int(time.time()),
            hmac_key=_hmac_key())
        payload["expires_in_seconds"] = import_void_preview.TOKEN_TTL_SECONDS
    return apply_field_visibility(payload, ctx)


@router.post("/upload-batch")
def upload_batch(
    files: list[UploadFile] = File(...),
    mode: str = Query("skip"),
    preview_tokens: list[str] = Form([]),   # 作废预演令牌（每个会作废的报销页一枚）
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> dict:
    """批量上传：N 个 .xlsx 归一个作业，后台逐文件导入。立即返回 job_id，前端轮询进度。"""
    _enforce_import_file_limit(files)
    mode = mode if mode in ("skip", "upsert") else "skip"
    if not files:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "未选择文件")
    record_access_log(ctx, "upload_batch", "import", {"count": len(files), "mode": mode})
    payloads = _verify_preview_tokens(preview_tokens, mode)
    if mode == "upsert" and len(payloads) >= 2:
        # 同批两个会作废的报销页：文件 #1 提交后文件 #2 的作废集合已变，而两份预演都是
        # 在同一库态下算的——逐文件独立事务顺序 commit 之下这不可能同时兑现。后端硬拒，
        # 不交给前端判合同交集（对抗核验证明前端在合同列表截断时会 fail open）。
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "修复模式一次只能导入一个会作废旧行的单合同报销页，请分批提交",
            headers={"X-Error-Code": "void_preview_multiple"})
    saved: list[tuple[str, str]] = []
    try:
        for f in files:
            name = Path(f.filename or "upload.xlsx").name
            if len(name) > 256:
                raise HTTPException(400, "文件名过长，请缩短后再上传")
            saved.append((_save_upload_to_temp(f, name), name))
        fingerprints = _fingerprints_by_file(payloads, saved)
        job = SysImportJob(created_by=ctx.user_id, mode=mode, total_files=len(saved), status="processing")
        db.add(job)
        import_job_queue.stage_files(db, job, saved, fingerprints)
        job_id = job.id
        db.commit()
    except pipeline.ArchiveError as exc:
        db.rollback()
        _log.exception("unable to stage batch import originals")
        raise HTTPException(500, "上传原件未能保存，请重试") from exc
    finally:
        for path, _ in saved:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                _log.warning("unable to remove temporary batch upload", exc_info=True)
    notify_import_worker()
    return {"job_id": job_id, "total_files": len(saved), "status": "processing"}


def _process_warehouse_job(job_id: int, path: Path, filename: str, uploaded_by: str) -> None:
    file_hash = None
    try:
        file_hash = pipeline.sha256_file(str(path))
        sheet_titles: dict[str, str] = {}
        parsed = warehouse_analytics_import.parse_warehouse_workbook(path, sheet_titles=sheet_titles)
        if not any(parsed.values()):
            raise warehouse_analytics_import.WarehouseImportError("工作簿没有可导入的仓单")
        sheets = {
            title: {"documents": len(parsed[source]), "lines": sum(len(row.lines) for row in parsed[source])}
            for source, title in sheet_titles.items()
        }
        with SessionLocal.begin() as db:
            counts = warehouse_analytics_import.apply_warehouse_workbook(db, parsed)
            identical = pipeline.successful_batch_ids_by_hash(db, {file_hash}, file_type="warehouse")
            db.add(SysImportBatch(
                import_job_id=job_id, filename=filename, file_type="warehouse", file_hash=file_hash,
                uploaded_by=uploaded_by, status="skipped" if identical else "success",
                rows_total=sum(sheet["lines"] for sheet in sheets.values()),
                report_json={"warehouse_sources": sheets, **{f"warehouse_{key}": value for key, value in counts.items()}},
            ))
            summary = "，".join(f"{title} {sheet['documents']} 张（{sheet['lines']} 行明细）" for title, sheet in sheets.items())
            db.execute(update(SysImportJob).where(SysImportJob.id == job_id).values(
                status="done", done_files=1, finished_at=func.now(),
                note=f"{summary}。新增 {counts['inserted']}、更新 {counts['updated']}、未变更 {counts['unchanged']} 张单据。",
            ))
        return
    except (warehouse_analytics_import.WarehouseImportError, UploadSafetyError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001
        # SQLAlchemy 异常正文可能包含仓单字段和绑定参数。
        _log.error("warehouse import job=%s failed: %s", job_id, type(exc).__name__)
        error = "仓单导入失败，本次数据已回滚。请联系管理员核对作业。"
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            _log.warning("unable to remove temporary workbook for job=%s", job_id)
    with SessionLocal.begin() as db:
        if file_hash:
            db.add(SysImportBatch(
                import_job_id=job_id, filename=filename, file_type="warehouse", file_hash=file_hash,
                uploaded_by=uploaded_by, status="failed", rows_error=1,
                report_json={"warehouse_error": error},
            ))
        db.execute(update(SysImportJob).where(SysImportJob.id == job_id).values(
            status="failed", error_files=1, finished_at=func.now(), note=error,
        ))


@router.post("/warehouse-workbook", status_code=202)
def upload_warehouse_workbook(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    ident: dict = Depends(current_identity),
) -> dict:
    """上传单本仓单工作簿，校验和写入使用同一个后台作业。"""
    username = ident.get("sub")
    if ident.get("authn") != "sys_user" or ident.get("fb") or not username:
        raise HTTPException(403, "仓单导入需要实名账号")
    account = db.scalar(select(SysUser).where(
        SysUser.username == username, SysUser.is_active.is_(True), SysUser.deleted_at.is_(None),
    ))
    if account is None:
        raise HTTPException(403, "账号不存在或已停用")
    if not permissions.page_permission_allowed(
        role=account.role, permission_map=permissions.effective_for_user(account), page_key="page_import",
    ):
        raise HTTPException(403, "没有数据导入权限")
    filename = Path(file.filename or "仓单.xlsx").name
    if len(filename) > 256:
        raise HTTPException(400, "文件名过长，请缩短后再上传")
    path = Path(_save_upload_to_temp(file, filename))
    try:
        job = SysImportJob(created_by=username, mode="warehouse", total_files=1, status="processing")
        db.add(job)
        db.flush()
        job_id = job.id
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    background_tasks.add_task(_process_warehouse_job, job_id, path, filename, username)
    return {"job_id": job_id, "total_files": 1, "status": "processing"}


def _job_dict(j: SysImportJob) -> dict:
    return {
        "id": j.id, "created_by": j.created_by, "created_at": j.created_at,
        "finished_at": j.finished_at, "status": j.status, "mode": j.mode,
        "total_files": j.total_files, "done_files": j.done_files,
        "error_files": j.error_files, "note": _public_job_note(j.note),
    }


@router.get("/jobs")
def list_jobs(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(
        select(SysImportJob).order_by(desc(SysImportJob.created_at)).limit(50)
    ).scalars().all()
    return [_job_dict(j) for j in rows]


@router.get("/jobs/{job_id}")
def job_detail(job_id: int, db: Session = Depends(get_db)) -> dict:
    j = db.get(SysImportJob, job_id)
    if j is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "作业不存在")
    batches = db.execute(
        select(SysImportBatch).where(SysImportBatch.import_job_id == job_id)
        .order_by(SysImportBatch.id)
    ).scalars().all()
    files = db.scalars(select(SysImportJobFile).where(SysImportJobFile.job_id == job_id)
                       .order_by(SysImportJobFile.position)).all()
    result = _job_dict(j)
    if not files and j.mode in ("skip", "upsert") and j.status == "processing" and not result["note"]:
        result["note"] = "旧作业没有逐文件清单，服务重启后无法自动续跑。请先核对已入库批次。"
    return {**result, "files": [{
        "position": f.position, "filename": f.filename, "status": f.status,
        "batch_id": f.batch_id, "note": _public_job_note(f.note),
    } for f in files], "batches": [{
        "id": b.id, "filename": b.filename, "file_type": b.file_type, "status": b.status,
        "rows_total": b.rows_total, "rows_inserted": b.rows_inserted,
        "rows_skipped": b.rows_skipped, "rows_error": b.rows_error,
        "rows_inactive": b.rows_inactive,
    } for b in batches]}


@router.get("/batches")
def list_batches(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(
        select(SysImportBatch).order_by(desc(SysImportBatch.uploaded_at)).limit(100)
    ).scalars().all()
    return [{
        "id": b.id, "filename": b.filename, "file_type": b.file_type, "status": b.status,
        "uploaded_at": b.uploaded_at, "uploaded_by": b.uploaded_by, "rows_total": b.rows_total,
        "rows_inserted": b.rows_inserted, "rows_skipped": b.rows_skipped,
        "rows_error": b.rows_error, "rows_inactive": b.rows_inactive,
    } for b in rows]


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: int, db: Session = Depends(get_db)) -> dict:
    b = db.get(SysImportBatch, batch_id)
    if b is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "批次不存在")
    issue_count = db.scalar(
        select(func.count()).select_from(SysImportError)
        .where(SysImportError.batch_id == batch_id)
    )
    errors = db.execute(
        select(SysImportError).where(SysImportError.batch_id == batch_id)
        .order_by(SysImportError.id).limit(500)
    ).scalars().all()
    return {
        "id": b.id, "filename": b.filename, "file_type": b.file_type, "status": b.status,
        "uploaded_at": b.uploaded_at, "uploaded_by": b.uploaded_by,
        "report": _public_import_report(b.report_json),
        "issue_count": issue_count,
        "errors": [{"row_no": e.row_no,
                    "nature": "提示" if e.error_type in SOFT_ERROR_TYPES else "错误",
                    "error_type": e.error_type,
                    "detail": e.error_detail} for e in errors],
    }


@router.get("/batches/{batch_id}/errors.csv")
def batch_errors_csv(
    batch_id: int,
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> FileResponse:
    if db.get(SysImportBatch, batch_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "批次不存在")
    record_access_log(ctx, "download_errors", f"import_batch:{batch_id}")
    fd, tmp = tempfile.mkstemp(prefix="it-data-import-issues-", suffix=".csv")
    try:
        try:
            output = os.fdopen(fd, "w", encoding="utf-8-sig", newline="")
        except Exception:
            try:
                os.close(fd)
            except Exception:
                _log.warning("Failed to close error CSV temporary file", exc_info=True)
            raise
        try:
            writer = csv.writer(output)
            writer.writerow(("行号", "性质", "问题类型", "问题明细"))
            rows = db.execute(
                select(SysImportError.row_no, SysImportError.error_type,
                       SysImportError.error_detail)
                .where(SysImportError.batch_id == batch_id)
                .order_by(SysImportError.id)
                .execution_options(yield_per=1000)
            )
            for row_no, error_type, error_detail in rows:
                nature = "提示" if error_type in SOFT_ERROR_TYPES else "错误"
                writer.writerow(
                    _safe_csv_cell(value)
                    for value in (row_no, nature, error_type, error_detail))
        except Exception:
            try:
                output.close()
            except Exception:
                _log.warning("Failed to close error CSV output", exc_info=True)
            raise
        else:
            output.close()
        db.rollback()
        return _DeletingFileResponse(
            tmp, media_type="text/csv; charset=utf-8",
            filename=f"import-batch-{batch_id}-issues.csv",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            _log.warning("Failed to rollback error CSV query", exc_info=True)
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        except Exception:
            _log.warning("Failed to remove error CSV temporary file", exc_info=True)
        raise
