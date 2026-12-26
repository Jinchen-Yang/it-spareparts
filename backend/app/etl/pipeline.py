"""导入编排：校验→hash→锁→batch→read→transform→load→report（§6.1/§6.6）。"""
import hashlib
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import pandas as pd
from sqlalchemy import select, text, update, or_
from sqlalchemy.orm import Session

from app import business_time
from app.config import DATA_CHANGE_ADVISORY_LOCK_KEY, get_settings
from app.etl import cleaner, expense_void, loader, mapping, reader, sheet_selection
from app.models.maintenance import FProjectExpense
from app.etl.reader import ReaderError
from app.etl.transform import (
    SOFT_ERROR_TYPES, ErrorRec, TransformResult, transform,
)
from app.models.system import SysImportBatch, SysImportError, SysRawFile
from app.services import data_quality_amount_mismatch

_ARCHIVE_HASH_RE = re.compile(r"[0-9a-f]{64}")
_ARCHIVE_ERROR_MESSAGE = "原始文件归档失败"
# 归档暂存文件统一用可辨认的名字：进程在暂存→原子替换之间死掉留下的残片，
# 由 raw_archive_gc 按 mtime 超过一天回收（正式归档是 {sha256}.xlsx，永不冲突）。
ARCHIVE_STAGING_PREFIX = "staging-"
ARCHIVE_STAGING_SUFFIX = ".part"
_log = logging.getLogger(__name__)


class DuplicateFileError(Exception):
    """同 hash 文件已成功导入。"""

    def __init__(self, batch_id: int):
        self.batch_id = batch_id
        super().__init__("该文件已成功导入")


class ArchiveError(RuntimeError):
    """原始文件无法安全归档。"""

    def __init__(self):
        super().__init__(_ARCHIVE_ERROR_MESSAGE)


class _ArchiveDestinationChanged(Exception):
    pass


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# 全项目批量传输网关（maintenance_bulk_import）自 D-16 起把原件 sha256 记进
# file_hash（同时归档到 sys_raw_file）。它与通用导入是不同协议命名空间：同一份
# 销售订单导出先走批量网关、再走通用导入是合法的，不能被判成"该文件已成功导入"。
_ISOLATED_BATCH_TYPES = ("maint_bulk", "maint_contract", "maint_receipt", "return_receipts", "warehouse")


def successful_batch_ids_by_hash(
    session: Session,
    file_hashes: set[str],
    *,
    file_type: str | None = None,
) -> dict[str, int]:
    if not file_hashes:
        return {}
    query = select(SysImportBatch.file_hash, SysImportBatch.id).where(
        SysImportBatch.file_hash.in_(file_hashes),
        SysImportBatch.status == "success",
    )
    if file_type is not None:
        query = query.where(SysImportBatch.file_type == file_type)
    else:
        query = query.where(SysImportBatch.file_type.not_in(_ISOLATED_BATCH_TYPES))
    rows = session.execute(query).all()
    return {file_hash: batch_id for file_hash, batch_id in rows}


def _archive_digest(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _open_archive_temp(fd: int):
    return os.fdopen(fd, "wb")


def _close_archive_fd(fd: int) -> None:
    os.close(fd)


def _archive_lstat(path: str) -> os.stat_result:
    return os.lstat(path)


def _archive_digest_regular(path: str, expected_stat: os.stat_result) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        opened_stat = os.fstat(fd)
        if not stat.S_ISREG(opened_stat.st_mode):
            raise ArchiveError()
        if (opened_stat.st_dev, opened_stat.st_ino) != (
            expected_stat.st_dev,
            expected_stat.st_ino,
        ):
            raise _ArchiveDestinationChanged()
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
        try:
            current_stat = _archive_lstat(path)
        except FileNotFoundError:
            raise _ArchiveDestinationChanged()
        if not stat.S_ISREG(current_stat.st_mode):
            raise ArchiveError()
        if (current_stat.st_dev, current_stat.st_ino) != (
            opened_stat.st_dev,
            opened_stat.st_ino,
        ):
            raise _ArchiveDestinationChanged()
    except Exception:
        try:
            _close_archive_fd(fd)
        except Exception:
            _log.warning("archive destination fd close failed", exc_info=True)
        raise
    _close_archive_fd(fd)
    return digest.hexdigest()


def _copy_archive_chunks(source_path: str, temp_file) -> str:
    digest = hashlib.sha256()
    with open(source_path, "rb") as source:
        while chunk := source.read(1 << 20):
            temp_file.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def _flush_archive_temp(temp_file) -> None:
    temp_file.flush()


def _fsync_archive_temp(temp_file) -> None:
    os.fsync(temp_file.fileno())


def _replace_archive_temp(temp_path: str, dest_path: str) -> None:
    os.replace(temp_path, dest_path)


def _remove_archive_temp(temp_path: str) -> None:
    os.remove(temp_path)


def _archive(src_path: str, file_hash: str) -> str:
    if _ARCHIVE_HASH_RE.fullmatch(file_hash) is None:
        raise ArchiveError()

    settings = get_settings()
    dest = os.path.join(settings.raw_file_dir, f"{file_hash}.xlsx")
    try:
        if _archive_digest(src_path) != file_hash:
            raise ArchiveError()
        os.makedirs(settings.raw_file_dir, exist_ok=True)
        for _ in range(4):
            try:
                destination_stat = _archive_lstat(dest)
            except FileNotFoundError:
                break
            if not stat.S_ISREG(destination_stat.st_mode):
                raise ArchiveError()
            try:
                destination_hash = _archive_digest_regular(dest, destination_stat)
            except _ArchiveDestinationChanged:
                continue
            if destination_hash == file_hash:
                # 复用即重新引用：刷新 mtime 让这个 blob 重新进入 GC 宽限期，否则
                # 只预览未应用留下的旧孤儿会在预览→应用窗口里被当孤儿回收。
                os.utime(dest, follow_symlinks=False)
                return dest
            _log.warning("corrupt raw archive will be repaired")
            break
        else:
            raise ArchiveError()
    except ArchiveError:
        raise
    except Exception as exc:
        raise ArchiveError() from exc

    temp_path: str | None = None
    temp_file = None
    try:
        fd, temp_path = tempfile.mkstemp(
            dir=settings.raw_file_dir,
            prefix=ARCHIVE_STAGING_PREFIX,
            suffix=ARCHIVE_STAGING_SUFFIX,
        )
        try:
            temp_file = _open_archive_temp(fd)
        except Exception:
            try:
                _close_archive_fd(fd)
            except Exception:
                _log.warning("archive temporary fd close failed", exc_info=True)
            raise
        copied_hash = _copy_archive_chunks(src_path, temp_file)
        if copied_hash != file_hash:
            raise ArchiveError()
        _flush_archive_temp(temp_file)
        _fsync_archive_temp(temp_file)
        temp_file.close()
        temp_file = None
        _replace_archive_temp(temp_path, dest)
        temp_path = None
        return dest
    except Exception as exc:
        if temp_file is not None:
            try:
                temp_file.close()
            except Exception:
                _log.warning("archive temporary file close failed", exc_info=True)
        if temp_path is not None:
            try:
                _remove_archive_temp(temp_path)
            except FileNotFoundError:
                pass
            except Exception:
                _log.warning("archive temporary file cleanup failed", exc_info=True)
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError() from exc


def archive_bytes(data: bytes, file_hash: str) -> str:
    """内存中的上传原件按内容寻址归档，返回存储路径。

    与 ``run_import`` 走同一个 ``_archive``（临时文件 → 校验 sha256 → fsync →
    原子替换 → 已存在同 hash 文件即复用），供只读字节、不落临时上传文件的
    网关（全项目批量传输预览）复用，不另抄一份归档逻辑。
    """

    settings = get_settings()
    os.makedirs(settings.raw_file_dir, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=settings.raw_file_dir,
        prefix=ARCHIVE_STAGING_PREFIX,
        suffix=ARCHIVE_STAGING_SUFFIX,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        return _archive(temp_path, file_hash)
    finally:
        try:
            os.remove(temp_path)
        except FileNotFoundError:
            pass
        except Exception:
            _log.warning("archive upload temporary cleanup failed", exc_info=True)


def verify_archive(storage_path: str, file_hash: str) -> None:
    """核验已归档原件仍是 sha256 与 ``file_hash`` 相符的普通文件，否则 ``ArchiveError``。

    供把 ``storage_path`` 钉进 ``sys_raw_file`` 的写入方在同一事务里调用：预览到
    应用之间原件若被回收 / 换成软链 / 改写，登记行宁可不落。
    """

    if _ARCHIVE_HASH_RE.fullmatch(file_hash) is None or not storage_path:
        raise ArchiveError()
    try:
        current_stat = _archive_lstat(storage_path)
        if not stat.S_ISREG(current_stat.st_mode):
            raise ArchiveError()
        digest = _archive_digest_regular(storage_path, current_stat)
    except ArchiveError:
        raise
    except Exception as exc:
        raise ArchiveError() from exc
    if digest != file_hash:
        raise ArchiveError()


@dataclass
class LoadedWorkbook:
    """inspect → 选表 → 只物化选中页 → 列检查。run_import 与导入前预演共用。"""

    inspected: list
    selection: object
    selected_sheets: list
    expense_sheets: list
    primary: object | None

    @property
    def file_type(self) -> str | None:
        return self.selection.file_type


@dataclass
class TransformedWorkbook:
    result: TransformResult
    extra_report: dict = field(default_factory=dict)
    src_cols: list = field(default_factory=list)


def load_workbook(file_path: str, *, inspected: list | None = None) -> LoadedWorkbook:
    """读法只写一处：预演若自己再写一遍选表/物化，读出的 lines 集合就可能与真实
    导入不同——而 lines 集合正是作废集合的补集。

    inspected：调用方（precheck）已扫过表头时传入，省掉一次整包扫描（客户 3802 行
    文件实测 ≈3.5s）。run_import 不传。
    """
    # 先只扫描全部 sheet 的边界和表头；真正的值只加载选中的业务页，
    # 这是 inline-string 大工作簿避免 OOM 的关键边界。
    inspected_sheets = (inspected if inspected is not None
                        else reader.inspect_workbook(file_path, load_data=False))
    selection = sheet_selection.select_workbook_sheets(inspected_sheets)
    if not selection.selected:
        raise ReaderError(
            "无法识别文件类型，请确认是采购/销售/库存/维保出库/报销明细导出文件",
            code="no_recognized_sheet",
        )
    selected_sheets = reader.load_selected_workbook(
        file_path,
        [sheet.sheet_name for sheet in selection.selected],
        inspections=inspected_sheets,
    )

    # §17.5 调度：**有报销页才是项目追踪工作簿**——只吃报销页，其余可识别页
    # （系统导出的备件回填副本/手工粘贴件，非权威源）跳过并报告，防回环污染。
    # 没有报销页 → 老语义：导第一个可识别页（隐藏副本页/杂页不再拖垮整个文件），
    # 其余页在报告中列为 ignored_sheets 提示。
    expense_sheets = [
        sheet for sheet in selected_sheets if sheet.file_type == mapping.EXPENSE
    ]
    primary = None if expense_sheets else selected_sheets[0]
    return LoadedWorkbook(inspected_sheets, selection, selected_sheets,
                          expense_sheets, primary)


def _require_identity_columns(sheet) -> None:
    missing = mapping.missing_identity_columns(sheet.columns, sheet.file_type)
    if missing:
        raise ReaderError(
            mapping.identity_columns_message(sheet.file_type, missing),
            code="missing_identity_columns",
        )


def require_clean_workbook(loaded: LoadedWorkbook) -> None:
    """将被取用的页若有重复列名/缺必需身份列 → 整批拒绝。独立于 load_workbook，好让 run_import
    在它之前把 batch.file_type 落库（失败批次仍记录识别出的类型，与旧行为一致）。"""
    if loaded.expense_sheets:
        for s in loaded.expense_sheets:
            reader.require_clean_columns(s)
            _require_identity_columns(s)
    else:
        reader.require_clean_columns(loaded.primary)
        _require_identity_columns(loaded.primary)


def _dedupe_expense_lines_across_sheets(
    result: TransformResult, line_sheets: list[str],
) -> list[dict]:
    """跨报销页同键：同值＝同一笔费用保留首次；**不同值＝事实冲突，两条都不要**。

    2026-09-08 审查（P1）：此前只按 ``raw_line_id`` 去重、不比对行内容，注释里说的
    「完全相同的行」并没有真的校验。于是同一笔报销在两页金额不同（100 / 900）时
    静默保留第一页的 100、错误清单为空——最终入库金额由 Sheet 在工作簿里的先后
    顺序决定，而不是任何业务事实。

    同一张页内的同键重复本来就有守卫（``transform`` 的 ``composite_seen`` 报
    ``duplicate_key``），跨页缺的正是这一道。冲突时两边都不进写入计划：替用户挑
    一个就是替他改账，人必须自己去改表。
    """

    # 归属证明用的技术字段不参与比对：它们随页而变，不是业务事实。
    ignored = {"_order_raw_id", "_sheet_name", "anomaly_flags"}
    first: dict[str, tuple[str, int, dict]] = {}
    conflicts: dict[str, list[tuple[str, dict]]] = {}
    kept: list[tuple[str, dict]] = []
    for position, (sheet_name, line) in enumerate(zip(line_sheets, result.lines)):
        key = line["raw_line_id"]
        prior = first.get(key)
        if prior is None:
            first[key] = (sheet_name, position, line)
            kept.append((sheet_name, line))
            continue
        prior_sheet, _prior_position, prior_line = prior
        diff = {
            name: (prior_line.get(name), line.get(name))
            for name in set(prior_line) | set(line)
            if name not in ignored and prior_line.get(name) != line.get(name)
        }
        if not diff:
            continue
        conflicts.setdefault(key, []).append((sheet_name, line))
        detail = "；".join(
            f"{name}：{prior_sheet}={old!s} / {sheet_name}={new!s}"
            for name, (old, new) in sorted(diff.items())
        )
        result.errors.append(ErrorRec(
            0, "cross_sheet_conflict",
            f"报销明细 {key} 在「{prior_sheet}」与「{sheet_name}」两页取值不同，"
            f"两页都不入账，请改表后重传｜{detail}",
            dict(line),
            identity={
                "raw_line_id": key,
                "bxd_no": line.get("bxd_no"),
                "line_no": line.get("line_no"),
                "amount": line.get("amount"),
            },
        ))
    if not conflicts:
        return [line for _sheet_name, line in kept]
    return [line for _sheet_name, line in kept if line["raw_line_id"] not in conflicts]


_DUPLICATE_LINE_ERROR = "duplicate_raw_line_id_conflict"
# 反馈范围：采购/销售同文件明细身份重复。WBDD 的父子身份由其专用快照/loader
# 契约处理，不在通用重复门禁里扩大。
_DUPLICATE_LINE_FILE_TYPES = (mapping.PURCHASE, mapping.SALES)
_NO_FACTS_FILE_TYPES = (mapping.PURCHASE, mapping.SALES, mapping.MAINTENANCE)


def _source_value_key(value):
    """重复行内容比较用：空值归一，数值按 Decimal，日期按 isoformat。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value)).normalize()
        except InvalidOperation:
            return str(value).strip()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value).strip()


def _source_line_id_column(file_type: str) -> str | None:
    return next(
        (source for source, internal in mapping.MAPPINGS[file_type]["line"].items()
         if internal == "raw_line_id"),
        None,
    )


def _duplicate_source_groups(
    source_df: pd.DataFrame, file_type: str,
) -> dict[str, list[tuple[int, tuple]]]:
    """按源数据行扫描整个文件（不依赖 loader 分块），返回重复身份组。

    签名包含**全部源列**（表头、快照、对账区、未知列），不是 transform 后的
    精简 line dict；同 ID 换父单或只改头字段也必须判为内容不一致。
    """
    column = _source_line_id_column(file_type)
    if column is None or column not in source_df.columns:
        return {}
    columns = list(source_df.columns)
    line_position = columns.index(column)
    groups: dict[str, list[tuple[int, tuple]]] = {}
    for index, values in zip(source_df.index,
                             source_df.itertuples(index=False, name=None)):
        key = cleaner.clean_str(values[line_position])
        if key is None:
            continue
        signature = tuple(_source_value_key(value) for value in values)
        groups.setdefault(key, []).append((int(index) + 1, signature))
    return {key: rows for key, rows in groups.items() if len(rows) > 1}


def _format_duplicate_source_diff(columns, occurrences) -> str:
    first_signature = occurrences[0][1]
    parts: list[str] = []
    for position, column in enumerate(columns):
        values = [(row_no, signature[position])
                  for row_no, signature in occurrences]
        if all(value == first_signature[position] for _row, value in values[1:]):
            continue
        rendered = " / ".join(
            f"第 {row_no} 行={value!s}" for row_no, value in values[:4])
        if len(values) > 4:
            rendered += " 等"
        parts.append(f"{column}：{rendered}")
        if len(parts) >= 8:
            parts.append("等")
            break
    return "；".join(parts) or "源行内容不一致"


def _collapsed_duplicate_order_lines(
    result: TransformResult, extra_report: dict, source_df: pd.DataFrame | None,
) -> None:
    """同一文件内同 raw_line_id：整行源内容相同计重复并折叠；不同整批拒绝。

    判定在 loader.load 之前、对整张源表一次完成（不按 loader 分块），错误
    带源数据行号；同 ID 不同父单/不同表头快照值都属于内容不一致。WBDD 不在
    本门禁范围。
    """
    if result.file_type not in _DUPLICATE_LINE_FILE_TYPES or source_df is None:
        return
    groups = _duplicate_source_groups(source_df, result.file_type)
    if not groups:
        return
    columns = list(source_df.columns)
    conflicting: set[str] = set()
    identical: set[str] = set()
    collapsed = 0
    for key, occurrences in groups.items():
        signatures = [signature for _row_no, signature in occurrences]
        if all(signature == signatures[0] for signature in signatures[1:]):
            identical.add(key)
            collapsed += len(occurrences) - 1
            continue
        conflicting.add(key)
        row_numbers = "、".join(str(row_no) for row_no, _sig in occurrences[:10])
        if len(occurrences) > 10:
            row_numbers += " 等"
        detail = _format_duplicate_source_diff(columns, occurrences)
        first_line = next(
            (line for line in result.lines if line["raw_line_id"] == key), None)
        identity = {
            "raw_line_id": key,
            "source_rows": [row_no for row_no, _sig in occurrences],
        }
        if first_line is not None:
            identity.update({
                "line_no": first_line.get("line_no"),
                "raw_order_id": first_line.get("_order_raw_id"),
            })
        result.errors.append(ErrorRec(
            occurrences[1][0],
            _DUPLICATE_LINE_ERROR,
            f"明细数据ID {key} 在文件内重复且源内容不一致（数据行 {row_numbers}）："
            f"{detail}",
            {"raw_line_id": key,
             "source_rows": [row_no for row_no, _sig in occurrences]},
            identity=identity,
        ))
    kept: list[dict] = []
    seen_identical: set[str] = set()
    for line in result.lines:
        key = line["raw_line_id"]
        if key in conflicting:
            continue
        if key in identical:
            if key in seen_identical:
                continue
            seen_identical.add(key)
        kept.append(line)
    result.lines = kept
    if collapsed:
        extra_report["duplicate_lines_collapsed"] = collapsed


def _ensure_importable_result(result: TransformResult) -> None:
    """数据库写入前的批次门禁：重复明细冲突必拒；只有硬错误且无可导入事实才全错。

    合法的「有单头无明细」WBDD 由 result.orders 证明；空文件（无错误）不算全错；
    全部已存在 skip 会保留 result.lines，由 loader 按 skipped 计数，不在这里误杀。
    只有软标记（草稿/已取消空 PN、在途缺日期等）且没有明细/单头时仍按成功处理，
    由 loader 记 0 硬错误；软硬混合且无事实才整批拒绝。
    """
    conflicts = [
        error for error in result.errors
        if error.error_type == _DUPLICATE_LINE_ERROR
    ]
    if conflicts:
        raise ReaderError(
            f"文件中存在同一明细数据ID但内容不一致的重复行（{len(conflicts)} 处），"
            "整批未导入。请修正为唯一明细ID或统一内容后重试；详见批次错误明细。",
            code=_DUPLICATE_LINE_ERROR,
        )
    if result.file_type not in _NO_FACTS_FILE_TYPES:
        return
    if result.lines or result.orders:
        return
    if not any(error.error_type not in SOFT_ERROR_TYPES for error in result.errors):
        return
    raise ReaderError(
        f"本文件 {result.rows_total} 行数据均未形成可导入事实（详见批次错误明细），"
        "整批未导入。",
        code="no_importable_rows",
    )


def _failure_report(result: TransformResult, extra_report: dict,
                    src_cols: list) -> dict:
    """ReaderError 失败批次的留痕：保留已解析行数/错误/告警，不用单行错误覆盖。

    计数口径与 loader 成功报告一致：source_rows_total 是源数据行数（重复折叠
    不改变它），fact_rows_error 排除软告警，对账坏值警告单列。
    """
    return {
        "file_type": result.file_type,
        "source_rows_total": result.rows_total,
        "fact_rows_error": sum(
            1 for error in result.errors
            if error.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "rows_skipped_no_data": result.rows_skipped_no_data,
        "reconciliation_value_warnings": sum(
            1 for error in result.errors
            if error.error_type in ("bad_reconciliation_amount",
                                    "bad_source_modified_time")),
        "missing_price_columns": not mapping.has_price_columns(
            src_cols, result.file_type),
        "errors_preview": [
            {"row_no": error.row_no, "error_type": error.error_type,
             "detail": error.error_detail}
            for error in result.errors[:10]
        ],
        **extra_report,
    }


def transform_workbook(loaded: LoadedWorkbook) -> TransformedWorkbook:
    """transform + 多报销页合并 + 跨页去重，同样只写一处（同上理由）。"""
    selection, expense_sheets, primary = (
        loaded.selection, loaded.expense_sheets, loaded.primary)
    if expense_sheets:
        # 多报销页合并成一次装载：单次合同级替换（修复模式不互删）、计数不虚高
        result = transform(expense_sheets[0].df, mapping.EXPENSE,
                           anchor=expense_sheets[0].anchor)
        if len(expense_sheets) > 1:
            for e in result.errors:
                e.error_detail = f"[{expense_sheets[0].sheet_name}] {e.error_detail}"
            line_sheets = [expense_sheets[0].sheet_name] * len(result.lines)
            for s in expense_sheets[1:]:
                r = transform(s.df, mapping.EXPENSE, anchor=s.anchor)
                for e in r.errors:
                    e.error_detail = f"[{s.sheet_name}] {e.error_detail}"
                result.errors.extend(r.errors)
                result.rows_total += r.rows_total
                result.rows_inactive += r.rows_inactive
                result.rows_skipped_no_data += r.rows_skipped_no_data
                line_sheets.extend([s.sheet_name] * len(r.lines))
                result.lines.extend(r.lines)
                result.expense_anchors.extend(r.expense_anchors)
            result.lines = _dedupe_expense_lines_across_sheets(
                result, line_sheets)
        extra_report = {
            "expense_sheets": [s.sheet_name for s in expense_sheets],
            "skipped_sheets": [f"{s.sheet_name}（{s.file_type}，此类数据请用氚云原生导出单独上传）"
                               for s in selection.ignored_recognized],
        }
        return TransformedWorkbook(result, extra_report,
                                   list(expense_sheets[0].df.columns))
    result = transform(primary.df, primary.file_type)
    extra_report = {}
    _collapsed_duplicate_order_lines(result, extra_report, primary.df)
    if selection.ignored_recognized:
        extra_report["ignored_sheets"] = [
            f"{s.sheet_name}（{s.file_type}，多页文件只导第一个可识别页）"
            for s in selection.ignored_recognized
        ]
    return TransformedWorkbook(result, extra_report, list(primary.df.columns))


def _persist_import_errors(session: Session, batch_id: int, errors) -> None:
    """把行级错误写入批次明细。raw_row 只留单元格；identity 另存归一身份。"""
    for error in errors:
        raw_row = error.raw_row
        if error.identity:
            raw_row = {
                **(raw_row or {}),
                "_identity": {
                    key: (value if value is None or isinstance(value, (int, str)) else str(value))
                    for key, value in error.identity.items()
                },
            }
        session.add(SysImportError(
            batch_id=batch_id,
            row_no=error.row_no,
            error_type=error.error_type,
            error_detail=error.error_detail,
            raw_row=raw_row,
        ))


def run_import(session: Session, file_path: str, original_name: str,
               uploaded_by: str | None = None, mode: str = "skip",
               import_job_id: int | None = None,
               auto_assign_maintenance_projects: bool = False, expected_void_fingerprint: str | None = None,
               require_void_preview: bool = False, expected_file_hash: str | None = None) -> SysImportBatch:
    """对单个 .xlsx 执行完整导入。返回 batch（含 report_json）。

    校验在 API 层（扩展名/大小）；此处做 hash 去重 + 锁 + 入库。
    import_job_id：批量作业归组（单文件上传为 None）；成功/失败批次都带上，便于作业详情聚合。
    """
    if expected_file_hash is None:
        file_hash = sha256_file(file_path)
    else:
        # 已登记的批量原件必须与清单一致；提交前 _archive 也使用同一摘要复核原件。
        verify_archive(file_path, expected_file_hash)
        file_hash = expected_file_hash

    # 1) 应用级导入锁先行（同一时间仅一个导入；顺带消除"去重检查在加锁前"的并发竞态）
    session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {"k": DATA_CHANGE_ADVISORY_LOCK_KEY},
    )

    def new_batch(status: str) -> SysImportBatch:
        return SysImportBatch(
            filename=original_name,
            file_type="unknown",
            file_hash=file_hash,
            uploaded_by=uploaded_by,
            import_job_id=import_job_id,
            status=status,
        )

    # 2) 固定维保回填工作簿必须先于通用 hash 去重分流，否则历史同 hash
    # 成功批次会把“入口错误”误报成“重复文件”。同时，损坏/超限等 ReaderError
    # 仍需建立失败批次，保证批量作业逐文件审计完整。
    try:
        reader.reject_roundtrip_workbook(file_path)
    except ReaderError as exc:
        batch = new_batch("failed")
        batch.report_json = {"error": str(exc)}
        session.add(batch)
        session.flush()
        raise

    # 3) hash 去重：skip 模式拒绝重复成功文件（幂等）；upsert(修复)模式是"显式要求重处理"。
    #    旧成功批次必须等新批次完整通过后再 supersede；否则新文件预检/装载失败会破坏
    #    既有成功审计链。两次状态切换在同一事务 flush，仍满足 success hash 偏唯一索引。
    duplicate_batch_id = successful_batch_ids_by_hash(session, {file_hash}).get(file_hash)
    if duplicate_batch_id is not None:
        if mode != "upsert":
            raise DuplicateFileError(duplicate_batch_id)

    # 4) 建 batch（先占位，类型稍后回填）
    batch = new_batch("processing")
    session.add(batch)
    session.flush()  # 取 batch.id

    failure_report: dict | None = None
    facts_write_started = False
    void_preview_conflict = False
    try:
        loaded = load_workbook(file_path)
        batch.file_type = loaded.file_type
        require_clean_workbook(loaded)
        selection, expense_sheets = loaded.selection, loaded.expense_sheets

        snapshot = business_time.business_today()

        # Capture identities from the same reader-selected page before PN/qty
        # validation can discard source rows. This private set belongs to the
        # import event, not the mutable facts' latest import_batch_id.
        wbdd_source_snapshot = None
        wbdd_status_snapshot = None
        if loaded.primary is not None and loaded.primary.file_type == mapping.MAINTENANCE:
            from app.services import maintenance_source_status_snapshot, maintenance_wbdd_source_snapshot

            wbdd_source_snapshot = maintenance_wbdd_source_snapshot.capture_source_snapshot(
                loaded.primary.df,
                sheet_name=loaded.primary.sheet_name,
                ignored_wbdd_sheets=[
                    sheet.sheet_name for sheet in selection.ignored_recognized
                    if sheet.file_type == mapping.MAINTENANCE
                ],
            )
            wbdd_status_snapshot = maintenance_source_status_snapshot.capture_source_status_snapshot(
                loaded.primary.df,
            )

        transformed = transform_workbook(loaded)
        result, extra_report, src_cols = (
            transformed.result, transformed.extra_report, transformed.src_cols)
        failure_report = _failure_report(result, extra_report, src_cols)
        if wbdd_source_snapshot is not None:
            wbdd_source_snapshot = maintenance_wbdd_source_snapshot.block_snapshot_errors(
                wbdd_source_snapshot, result.errors)
            wbdd_source_snapshot.update({
                "mode": mode,
                "file_hash": file_hash,
                "captured_at": datetime.now(timezone.utc).isoformat(),
            })

        # 错误行入 sys_import_error（失败批次也保留，便于按行修正）。
        # 装载期才发现的行（例如销售单多项目归属）在 load 之后补记。
        recorded_error_count = len(result.errors)
        _persist_import_errors(session, batch.id, result.errors)

        # 数据库写入前统一门禁：重复明细冲突保守整批拒绝；全部数据行被拒且没有
        # 可接受事实（明细或单头）时不得显示成功。放在 loader.load 之前，异常只
        # 提交失败批次/错误明细，不会留下半截业务事务。
        _ensure_importable_result(result)

        # §17.4 修复模式=以本表为准（合同级删除重建）：半截行/撞键行意味着"本表"
        # 不完整，此时整表替换会静默丢账，必须先修再导。
        #
        # missing_link 是唯一例外，也是唯一能按类型放行的错误：xsdd 直到
        # transform.py 的归集键那一步才求值，其余错误全部在此之前 continue——
        # 那些行**可能带着完整 XSDD**，error_type 对「这行属不属于某个被重建的
        # 合同」零信息量，故一律仍拦（duplicate_key 更要拦：第一行已进 lines 并
        # 会 UPDATE 掉库里的记录）。missing_link 则按定义即可证明无合同，对重建
        # 范围零贡献。放行的安全性不靠这条门禁，靠 loader 消费的
        # expense_void.classify 两道抑制——门禁判断错了钱也丢不了，反之不成立。
        #
        # 刻意不把门禁对齐到 SOFT_ERROR_TYPES：在途单常带 XSDD，其幂等键与日期
        # 无关，一张已入库单据被退回改「进行中」后重导会静默作废旧行。只对齐计
        # 数与展示（loader/imports 已如此），不对齐作废门禁。
        if expense_sheets and mode == "upsert":
            blocking = expense_void.blocking_errors(result)
            if blocking:
                raise ReaderError(
                    f"修复模式（以本表为准）要求报销页无错误行：发现 {len(blocking)} 行错误"
                    "（详见批次错误明细），本次未导入。请修正后重试，或改用「跳过」模式仅补新行。")
            # 会真的作废的形态（单合同 + 锚定 + 无排除行）必须带着预演承诺进来。
            # 强制放在 HTTP 入口（require_void_preview 由 /upload 与 /upload-batch 传
            # True），不写死在 run_import 内部：既有直接调用 run_import 的路径与用例
            # 不受影响，而两个公开入口都没有绕过预演的后门。
            if (require_void_preview and expected_void_fingerprint is None
                    and expense_void.is_armed(expense_void.plan_inputs(result, mode=mode))):
                raise ReaderError(
                    "修复模式导入单合同项目工作簿报销页必须先完成作废预演（导入页会在预检后"
                    "自动预演并展示将作废的行），本次未导入。",
                    code="void_preview_required")

        maintenance_lock_envelope = None
        assignment_service = None
        warehouse_service = None
        if wbdd_source_snapshot is not None:
            from app.services.maintenance_wbdd_identity import validate_source_identities

            validate_source_identities(session, result, wbdd_source_snapshot)
        if auto_assign_maintenance_projects and result.file_type == mapping.MAINTENANCE:
            # 身份锁与所有可能既有目标必须早于 WBDD 事实行锁；load 后只能
            # 在此信封内 apply，禁止 order/line → workbook_state 反序。
            from app.services import maintenance_source_assignments as assignment_service
            from app.services import maintenance_warehouse as warehouse_service

            target_project_ids = assignment_service.prelock_import_assignment_targets(
                session,
                order_heads=result.orders.values(),
            )
            maintenance_lock_envelope = loader.MaintenanceImportLockEnvelope(
                target_project_ids=set(target_project_ids)
            )

        # 归档/原件留痕必须等 loader 成功：VoidPlanDrift 的公开契约是
        # 「409 + 失败批次留痕」，失败批次由 API commit；此时既不能留下
        # SysRawFile 行，也不能已把文件物理归档。
        #
        # 报销装载另放进保存点：VoidPlanDrift 只由 expense_void.assert_fingerprint
        # 在 loader._load_expense 的两道预演复核点抛出，第二道之前
        # lock_workbook_states 会为缺失项目补建 revision=0 的工作簿状态行。
        # 保存点在 loader 任何写入之前建立（begin_nested 先 flush 已加入的批次/
        # 错误明细，它们留在保存点外），预演失效时回滚保存点即可证明载荷期没有
        # 留下任何副作用；失败批次仍在外层事务里，由 API 按既有契约提交。
        facts_write_started = True

        def _load() -> dict:
            return loader.load(
                session,
                result,
                batch.id,
                snapshot,
                mode=mode,
                operated_by=uploaded_by,
                audit_overwrites=True,
                maintenance_lock_envelope=maintenance_lock_envelope, expected_void_fingerprint=expected_void_fingerprint)

        if result.file_type == mapping.EXPENSE:
            try:
                with session.begin_nested():
                    counts = _load()
            except expense_void.VoidPlanDrift:
                # 保存点已回滚：业务事实、归因、revision 与补建的工作簿状态行
                # 都不存在；该异常保持原有 409 公开契约。
                void_preview_conflict = True
                raise
        else:
            counts = _load()
        blocked_order_ids = set(counts.pop("xsdd_blocked_order_ids", []) or [])
        if len(result.errors) > recorded_error_count:
            new_errors = result.errors[recorded_error_count:]
            _persist_import_errors(session, batch.id, new_errors)
            # 装载期才拒绝的需求单不能再被当成“文件里有、库里缺”的作废候选。
            if wbdd_source_snapshot is not None:
                wbdd_source_snapshot = maintenance_wbdd_source_snapshot.block_snapshot_errors(
                    wbdd_source_snapshot, new_errors,
                )

        storage_path = _archive(file_path, file_hash)
        session.add(SysRawFile(batch_id=batch.id, filename=original_name,
                               file_hash=file_hash, storage_path=storage_path))
        sales_project_sync = None
        if auto_assign_maintenance_projects and result.file_type == mapping.SALES:
            from app.services import maintenance_bulk_import

            # 复用 loader 已解析的 TransformResult，不重开 XLSX：_detect 走
            # read_only=False 会实体化每个 worksheet，抵消 load_selected_workbook
            # 的内存边界（真实销售导出有 19 个 sheet），也可能选到与已入库事实
            # 不同的那一张表（Codex P1，2026-09-03）。
            try:
                sales_project_sync = maintenance_bulk_import.sync_uploaded_sales_workbook(
                    session,
                    None,
                    original_name,
                    operated_by=uploaded_by or "system",
                    import_batch_id=batch.id,
                    detected_sheet=maintenance_bulk_import.transformed_sales_sheet(
                        result, source_columns=src_cols),
                )
            except (
                maintenance_bulk_import.BulkImportInvalid,
                maintenance_bulk_import.BulkImportConflict,
            ) as exc:
                # ReaderError is intentionally forbidden here: API callers
                # commit parse-failure batches, which would also commit the
                # already-loaded sales facts.  Integrity failure guarantees a
                # whole-transaction rollback in both single and batch upload.
                raise loader.ImportIntegrityError(
                    f"维保销售订单自动建项失败：{exc}"
                ) from exc
        auto_assignment = None
        if maintenance_lock_envelope is not None and assignment_service is not None:
            try:
                auto_assignment = assignment_service.auto_assign_imported_orders(
                    session,
                    operated_by=uploaded_by or "system",
                    source_order_ids=set(result.orders) - blocked_order_ids,
                    prelocked_states=maintenance_lock_envelope.states,
                    prelocked_projects=maintenance_lock_envelope.projects,
                )
            except (
                assignment_service.SourceAssignmentConflict,
                warehouse_service.MaintenanceWarehouseConflict,
            ) as exc:
                raise loader.ImportConcurrencyConflict(
                    "WBDD 自动归属在导入期间发生变化，请重试"
                ) from exc
        detection = data_quality_amount_mismatch.detect_imported_lines(
            session,
            file_type=result.file_type,
            raw_line_ids=[line["raw_line_id"] for line in result.lines],
            detected_by=uploaded_by,
        )

        report = {"file_type": batch.file_type, **counts,
                  "data_quality_detection": detection,
                  "rows_skipped_no_data": result.rows_skipped_no_data,
                  # 缺价格列留痕：即便用户确认导入了无金额文件，批次详情也能看到此告警
                  "missing_price_columns": not mapping.has_price_columns(
                      src_cols, result.file_type),
                  **extra_report,
                  "errors_preview": [
                      {"row_no": e.row_no, "error_type": e.error_type, "detail": e.error_detail}
                      for e in result.errors[:10]
                  ]}
        if result.file_type == mapping.MAINTENANCE:
            from app.etl.maintenance_addresses import address_report

            report["address_report"] = address_report(
                result.orders, result.maintenance_address_patches, mode=mode)
        if wbdd_source_snapshot is not None:
            report["_wbdd_source_snapshot"] = wbdd_source_snapshot
        if wbdd_status_snapshot is not None:
            report[maintenance_source_status_snapshot.SNAPSHOT_KEY] = (
                maintenance_source_status_snapshot.finalize_source_status_snapshot(
                    session, wbdd_status_snapshot, batch_id=batch.id, mode=mode,
                    file_hash=file_hash,
                )
            )
        if auto_assignment is not None:
            report["auto_assignment"] = auto_assignment
        if counts.get("xsdd_reassignments"):
            report["xsdd_reassignments"] = counts["xsdd_reassignments"]
        if counts.get("xsdd_project_conflicts"):
            report["xsdd_project_conflicts"] = counts["xsdd_project_conflicts"]
        if counts.get("row_write_failures"):
            report["row_write_failures"] = counts["row_write_failures"]
        if sales_project_sync is not None:
            report["maintenance_sales_project_sync"] = sales_project_sync
        batch.rows_total = counts["source_rows_total"]
        batch.rows_inserted = counts["fact_rows_inserted"]
        batch.rows_skipped = counts["fact_rows_skipped"]
        batch.rows_error = counts["fact_rows_error"]
        batch.rows_inactive = counts["rows_inactive"]
        batch.report_json = report
        if duplicate_batch_id is not None:
            session.execute(
                update(SysImportBatch).where(SysImportBatch.id == duplicate_batch_id)
                .values(status="superseded")
            )
        batch.status = "success"
        session.flush()
        return batch
    except ReaderError as exc:
        # VoidPlanDrift 只有在保存点已经回滚之后才保持「409 + 失败批次留痕」：
        # 报销装载在保存点内执行，异常出口先回滚整个载荷期（含
        # lock_workbook_states 为缺失项目补建的 revision=0 状态行），再由
        # void_preview_conflict 证明业务事实/归因/归档均未留下，只剩保存点外
        # 的批次与错误明细供 API 提交。其余 ReaderError（包括任何写入之后的）
        # 必须按完整性失败整事务回滚。
        if facts_write_started and not void_preview_conflict:
            # loader.load 之后任何解析类异常都不能走 API 的 ReaderError 路径
            # （外层会 commit 失败批次，连带提交已写入的业务半事务）。按完整性
            # 失败处理，单文件与批量入口都会整事务 rollback。
            raise loader.ImportIntegrityError(
                f"导入写入阶段失败，整批已回滚：{exc}"
            ) from exc
        batch.status = "failed"
        if failure_report is None:
            batch.report_json = {"error": str(exc)}
        else:
            # 解析/门禁失败也要保留已解析计数与错误预览，不能用单行错误覆盖；
            # 失败批次由 API 提交留痕，但业务事实/原件归档均尚未写入。
            batch.rows_total = failure_report["source_rows_total"]
            batch.rows_error = failure_report["fact_rows_error"]
            batch.rows_inactive = failure_report["rows_inactive"]
            batch.report_json = {**failure_report, "error": str(exc)}
        session.flush()
        raise


def preview_expense_void(session: Session, file_path: str, *, mode: str) -> dict:
    """导入前作废预演（纯读：不加锁、不建批次、不写任何东西）。

    读法与判定与 run_import 逐字节同源（load_workbook / transform_workbook /
    expense_void.classify），本函数没有任何一行自己的作废逻辑；与 loader 的差别只有
    候选行来自无锁投影而非加锁实体、以及不执行写入。返回的 fingerprint 由 HTTP 层
    签进令牌，loader 装载期复核（见 expense_void 模块 docstring）。

    status:
      not_applicable   非修复模式 / 无报销页 / 报销页为空（无合同）——不需要令牌
      will_be_rejected 门禁会整批拒绝（与 pipeline 门禁同一个 blocking_errors）
      suppressed       删除侧被 D-09 抑制（reason 说明原因）——不需要令牌，精确
      ready            会真的作废：给出逐行清单、金额与指纹（令牌由 API 层签发）
    """
    loaded = load_workbook(file_path)
    require_clean_workbook(loaded)
    if mode != "upsert" or not loaded.expense_sheets:
        return {"status": "not_applicable", "file_type": loaded.file_type}
    result = transform_workbook(loaded).result
    inputs = expense_void.plan_inputs(result, mode="upsert")
    base = {
        "file_type": loaded.file_type,
        "rows_incoming": len(inputs.incoming_ids),
        "dropped_no_contract": inputs.dropped_no_contract,
        "contracts": sorted(inputs.contracts),
        "anchored": inputs.anchored,
    }
    blocking = expense_void.blocking_errors(result)
    if blocking:
        return {"status": "will_be_rejected", "blocking_errors": len(blocking),
                "blocking_error_types": sorted(expense_void.iter_error_types(blocking)),
                **base}
    if inputs.suppressed_reason:
        return {"status": "suppressed", "reason": inputs.suppressed_reason, **base}
    if not expense_void.is_armed(inputs):
        return {"status": "not_applicable", **base}

    incoming_ids = sorted(inputs.incoming_ids)
    scope_contracts = expense_void.scope_contracts(inputs)
    predicates = []
    if incoming_ids:
        predicates.append(FProjectExpense.raw_line_id.in_(incoming_ids))
    if scope_contracts:
        predicates.append(FProjectExpense.linked_sales_order_no.in_(scope_contracts))
    existing = {
        row.raw_line_id: row
        for row in session.execute(
            select(
                FProjectExpense.raw_line_id, FProjectExpense.data_status,
                FProjectExpense.amount, FProjectExpense.linked_sales_order_no,
                FProjectExpense.bxd_no, FProjectExpense.line_no,
                FProjectExpense.expense_date, FProjectExpense.person,
                FProjectExpense.reason,
            ).where(or_(*predicates))
        )
    } if predicates else {}
    decision = expense_void.classify(existing, inputs)
    rows = expense_void.void_rows(decision, existing)
    (contract,) = inputs.contracts
    summary = {
        "rows": len(rows),
        "amount": format(expense_void.void_amount(decision, existing), "f"),
        "already_void_rows": len(decision.already_void_ids),
    }
    if len(rows) > VOID_PREVIEW_ROW_CAP:
        # 用户要对着「已逐行核对（共 N 行）」勾确认：清单不完整就不能签发令牌。
        # 不截断展示、不签令牌，让这一批在确认前就停下（Codex P1）。单合同报销页
        # 一次作废超过这个数本身就不是正常往返，应拆分或改用跳过模式。
        return {"status": "too_large", "contract": contract, "void": summary,
                "row_cap": VOID_PREVIEW_ROW_CAP, **base}
    return {
        "status": "ready",
        "contract": contract,
        "fingerprint": expense_void.fingerprint(decision, inputs, existing),
        "void": summary,
        "void_rows": rows,                 # 完整清单：确认框承诺的是每一行
        **base,
    }


# 超过此数不签令牌（见 preview_expense_void）。行是小字典，几千行的 JSON 仍在可接受范围。
VOID_PREVIEW_ROW_CAP = 5000
