"""项目总表 03 只读领用、退回数量的行展示与回传校验。"""
from __future__ import annotations

import io
from decimal import Decimal

from openpyxl import load_workbook

from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_workbook_v2_values import _v2_hash


V2_SHEET_PARTS = "03_备件明细"
V2_PART_ACTUAL_COLUMNS = ("领用数量", "退回数量")
V2_PART_ACTUAL_HASH = "领用退回参考哈希"


def part_actual_values(*, raw_order_id, part_id, actuals, seen) -> dict[str, Decimal | None]:
    """按导出顺序只在同单同备件的首行填量，缺少稳定身份的明细留空。"""
    key = (raw_order_id, part_id, None)
    issued = returned = None
    if raw_order_id and part_id is not None and key not in seen:
        seen.add(key)
        quantities = actuals.get(key)
        issued = quantities.issued_qty if quantities else Decimal(0)
        returned = quantities.returned_qty if quantities else Decimal(0)
    return {
        "领用数量": issued if issued is not None and issued.is_finite() else None,
        "退回数量": returned if returned is not None and returned.is_finite() else None,
    }


def _check_part_actual_formulas(data: bytes, ws) -> None:
    """data_only 会把没有缓存值的公式读成空白，重复明细和新增行都必须检查原格。"""
    columns = [cell.column for cell in ws[1] if cell.value in V2_PART_ACTUAL_COLUMNS]
    if not columns:
        return
    raw = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        sheet = raw[V2_SHEET_PARTS]
        sheet.reset_dimensions()
        start = min(columns)
        for row_no, row in enumerate(sheet.iter_rows(
                min_row=2, min_col=start, max_col=max(columns)), 2):
            if any(row[column - start].data_type == "f" for column in columns):
                raise WorkbookError("readonly_cell_modified",
                                    f"第 {row_no} 行领用数量和退回数量由系统回填，不能使用公式")
    finally:
        raw.close()


def part_actual_columns_present(headers: list[str]) -> bool:
    """旧模板不含两列。新模板必须同时保留且各出现一次。"""
    has_actuals = any(name in headers for name in V2_PART_ACTUAL_COLUMNS)
    if has_actuals and any(headers.count(name) != 1 for name in V2_PART_ACTUAL_COLUMNS):
        raise WorkbookError("readonly_cell_modified", "请保留唯一的领用数量、退回数量两列")
    return has_actuals


def check_part_actuals(
    values: list[object] | None, *, row_no: int, baseline: dict[str, str] | None = None,
) -> None:
    """无实体的新行只能留空。既有行对照下载时签名的参考值，允许此后实数变化。"""
    if baseline is None:
        if values is not None and any(value not in (None, "") for value in values):
            raise WorkbookError("readonly_cell_modified",
                                f"第 {row_no} 行领用数量和退回数量由系统回填，新增行请留空")
        return
    # 只有两列和对应的签名键都缺失时，才按旧版无参考列的行处理。
    actual_hash = _v2_hash(values) if values is not None else None
    if actual_hash != baseline.get(V2_PART_ACTUAL_HASH):
        raise WorkbookError("readonly_cell_modified",
                            f"第 {row_no} 行领用数量和退回数量为只读，请在系统更正后重新下载")
