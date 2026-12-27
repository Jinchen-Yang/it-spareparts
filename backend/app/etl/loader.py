"""幂等入库：维度 upsert（字段优先级）+ 事实去重 upsert + 库存求和（§6.4/§7.5）。

调用方（pipeline）负责事务边界与 batch。本模块所有写操作复用传入 session。
"""
from datetime import date

from sqlalchemy.orm import Session

from app.etl import mapping
from app.etl.loader_common import (
    ImportConcurrencyConflict,
    ImportIntegrityError,
    MaintenanceImportLockEnvelope,
    MergeChainError,
    WorkbookInvalidationConflictError,
    _upsert_parts,
)
from app.etl.loader_expense import _load_expense
from app.etl.loader_inventory import _load_inventory
from app.etl.loader_maintenance import _load_maintenance
from app.etl.loader_orders import _load_orders, _write_sales_reconciliation_snapshots
from app.etl.transform import TransformResult

# 保留原导入路径，异常和锁信封与各写入模块使用同一类型。
__all__ = [
    "load",
    "ImportConcurrencyConflict",
    "ImportIntegrityError",
    "MaintenanceImportLockEnvelope",
    "MergeChainError",
    "WorkbookInvalidationConflictError",
    "_upsert_parts",
    "_write_sales_reconciliation_snapshots",
]


def load(session: Session, result: TransformResult, batch_id: int, snapshot_date: date,
         mode: str = "skip", operated_by: str | None = None,
         audit_overwrites: bool = False,
         maintenance_lock_envelope: MaintenanceImportLockEnvelope | None = None, expected_void_fingerprint: str | None = None) -> dict:
    if result.file_type == mapping.INVENTORY:
        return _load_inventory(session, result, batch_id, snapshot_date,
                               operated_by, audit_overwrites)
    if result.file_type == mapping.MAINTENANCE:
        return _load_maintenance(
            session,
            result,
            batch_id,
            mode,
            operated_by,
            audit_overwrites,
            maintenance_lock_envelope,
        )
    if result.file_type == mapping.EXPENSE:
        return _load_expense(session, result, batch_id, mode, operated_by, audit_overwrites, expected_void_fingerprint=expected_void_fingerprint)
    return _load_orders(session, result, batch_id, mode, operated_by, audit_overwrites)
