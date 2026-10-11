"""固定模板的完整、私有留档；保留公式而不执行，所有工作表只读。"""

import hashlib
import io
import warnings
from datetime import date, datetime, time, timedelta
from pathlib import PurePosixPath
from time import monotonic
from uuid import UUID

from openpyxl import load_workbook
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.inventory_models import WorkbookArchive, WorkbookArchiveRow
from app.inventory_schemas import MAX_FILE_BYTES
from app.services.import_adapter import InvalidImportFile
from app.services.project_ledger import PARSE_LOCK, PARSE_SECONDS, _check_deadline, _preflight


def _value(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return {"days": value.days, "seconds": value.seconds, "microseconds": value.microseconds}
    return value


def parse_workbook_archive(content: bytes, filename: str) -> tuple[list[dict], list[dict]]:
    """结构损坏不入档；合法但模板不匹配的工作簿仍可完整入档。"""
    if PurePosixPath(filename).suffix.lower() != ".xlsx":
        raise InvalidImportFile("仅支持 .xlsx 格式的回收台账")
    if not content or len(content) > MAX_FILE_BYTES:
        raise InvalidImportFile("导入文件不能为空且不能超过 10 MiB")
    if not PARSE_LOCK.acquire(timeout=PARSE_SECONDS):
        raise InvalidImportFile("Excel 解析繁忙，请稍后重试")
    books = []
    try:
        deadline = monotonic() + PARSE_SECONDS
        with warnings.catch_warnings():
            warnings.filterwarnings("error", category=UserWarning, module=r"openpyxl(\.|$)")
            _preflight(content, deadline)
            for data_only in (False, True):
                books.append(
                    load_workbook(
                        io.BytesIO(content), read_only=True, data_only=data_only, keep_links=False
                    )
                )
            sheets, rows = [], []
            for sheet, cached in zip(books[0].worksheets, books[1].worksheets, strict=True):
                sheet.reset_dimensions()
                cached.reset_dimensions()
                headers = {}
                nonempty = 0
                for row_number, (cells, cache) in enumerate(
                    zip(sheet.iter_rows(), cached.iter_rows(), strict=True), start=1
                ):
                    _check_deadline(deadline)
                    values = []
                    for column, (cell, cache_cell) in enumerate(
                        zip(cells, cache, strict=True), start=1
                    ):
                        if row_number == 1 and cell.value is not None:
                            headers[column] = _value(cell.value)
                        if cell.value is None:
                            continue
                        values.append(
                            {
                                "column": column,
                                "coordinate": cell.coordinate,
                                "header": headers.get(column),
                                "value": _value(cell.value),
                                "data_type": cell.data_type,
                                "python_type": type(cell.value).__name__,
                                "number_format": cell.number_format,
                                "formula": cell.value if cell.data_type == "f" else None,
                                "cached_value": _value(cache_cell.value)
                                if cell.data_type == "f"
                                else None,
                            }
                        )
                    if values:
                        nonempty += 1
                        rows.append(
                            {"sheet_name": sheet.title, "row_number": row_number, "cells": values}
                        )
                sheets.append(
                    {
                        "name": sheet.title,
                        "nonempty_rows": nonempty,
                        "headers": [
                            {"column": col, "value": value} for col, value in headers.items()
                        ],
                    }
                )
            return sheets, rows
    except InvalidImportFile:
        raise
    except Exception:
        raise InvalidImportFile("Excel 文件损坏或结构不受支持，请使用回收台账模板") from None
    finally:
        for book in books:
            book.close()
        PARSE_LOCK.release()


def save_workbook_archive(
    database: Session,
    *,
    content: bytes,
    filename: str,
    actor_id: UUID,
    parsed: tuple[list[dict], list[dict]] | None = None,
) -> WorkbookArchive:
    """由调用方控制事务。冲突文件只复用同一个不可变原始档案。"""
    digest = hashlib.sha256(content).hexdigest()
    existing = database.scalar(select(WorkbookArchive).where(WorkbookArchive.file_sha256 == digest))
    if existing:
        return existing
    sheets, rows = parsed if parsed is not None else parse_workbook_archive(content, filename)
    archive_id = database.scalar(
        pg_insert(WorkbookArchive)
        .values(
            file_sha256=digest,
            file_name=filename,
            content=content,
            sheets=sheets,
            created_by=actor_id,
        )
        .on_conflict_do_nothing(index_elements=[WorkbookArchive.file_sha256])
        .returning(WorkbookArchive.id)
    )
    if archive_id:
        if rows:
            database.execute(
                insert(WorkbookArchiveRow), [{"archive_id": archive_id, **row} for row in rows]
            )
        return database.get(WorkbookArchive, archive_id)
    return database.scalar(select(WorkbookArchive).where(WorkbookArchive.file_sha256 == digest))
