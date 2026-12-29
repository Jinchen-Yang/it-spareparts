"""V2 隐藏元数据的签发、分块和回读校验。"""

from __future__ import annotations

import hashlib
import hmac
import json
import re

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.export_reference import _v2_readonly_sheet_hash
from app.services.maintenance_master.layout import (
    V2_ALL_SHEETS,
    V2_META_SIGNATURE_ALGORITHM,
    V2_PROTOCOL_ID,
    V2_SHEET_META,
    V2_SHEET_RETURN_LEDGER,
    V2_TEMPLATE_VERSION,
    _V2_META_SIGNATURE_DOMAIN,
)


def _v2_metadata_signature(metadata: dict[str, str], hmac_key: bytes) -> str:
    """Bind the complete export identity set to a server-only key.

    ``parts_row_ids`` / ``site_row_ids`` / ``expense_row_ids`` /
    ``receipt_row_ids`` drive the
    destructive "missing row = VOID" reconciliation.  Merely hiding those
    cells is not an integrity boundary, so every metadata field (including
    project and included sheets) is signed as one canonical envelope.
    """

    payload = json.dumps(
        {
            key: str(metadata[key])
            for key in sorted(metadata)
            if key != "metadata_hmac"
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(
        hmac_key,
        _V2_META_SIGNATURE_DOMAIN + payload,
        hashlib.sha256,
    ).hexdigest()


_META_CELL_SAFE_LENGTH = 30000
_META_CHUNK_SEP = "@"


def _chunk_meta_value(key: str, value: str) -> list[tuple[str, str]]:
    """Excel 单元格硬上限 32767：超长值（大项目 parts_base_hashes 实测 40KB+）
    会被静默截断，签名必炸（2.7.0 生产回归）。按 30000 分块为 key@2/@3...，
    读取端 _v2_meta 合并后再参与验签/使用。首块保留原名，兼容短值零分块。"""
    text = str(value)
    if len(text) <= _META_CELL_SAFE_LENGTH:
        return [(key, text)]
    chunks = [text[i:i + _META_CELL_SAFE_LENGTH]
              for i in range(0, len(text), _META_CELL_SAFE_LENGTH)]
    return [(key, chunks[0])] + [
        (f"{key}{_META_CHUNK_SEP}{n + 2}", chunk)
        for n, chunk in enumerate(chunks[1:])
    ]


def _v2_sign_meta_rows(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
    key_id, signing_key = get_settings().maintenance_manifest_signing_material()
    flat_rows: list[tuple[str, str]] = []
    for key, value in rows:
        flat_rows.extend(_chunk_meta_value(str(key), str(value)))
    signed_rows = [
        *flat_rows,
        ("metadata_hmac_algorithm", V2_META_SIGNATURE_ALGORITHM),
        ("metadata_hmac_key_id", key_id),
    ]
    # 签名覆盖「逻辑值（未分块）+ 算法/键ID」，与读取端合并后的全键一致。
    # 教训：3cf4f53 曾误签 dict(rows)（缺 algorithm/key_id 两键）导致全量必炸，
    # 由 test_v271 回归测试守住。
    metadata = dict(rows) | {
        "metadata_hmac_algorithm": V2_META_SIGNATURE_ALGORITHM,
        "metadata_hmac_key_id": key_id,
    }
    signed_rows.append(("metadata_hmac", _v2_metadata_signature(metadata, signing_key)))
    return signed_rows


def _v2_meta(wb) -> dict[str, str]:
    if V2_SHEET_META not in wb.sheetnames:
        raise WorkbookError("template_version_mismatch", "工作簿缺少 V2 元数据，请重新下载当前项目总表")
    raw: dict[str, str] = {}
    for row in wb[V2_SHEET_META].iter_rows(min_col=1, max_col=2):
        if not row[0].value:
            continue
        key = str(row[0].value).strip()
        raw[key] = str(row[1].value or "").strip()
    # 合并 2.7.1 分块（key@2/key@3... 按数字序拼接——字典序会让 @10 排在 @2 前）；
    # 签名在发射端按逻辑值计算，因此必须在任何使用/验签之前完成合并。
    merged: dict[str, str] = {}
    chunks: dict[str, list[tuple[int, str]]] = {}
    for key, value in raw.items():
        if (_META_CHUNK_SEP in key
                and key.rsplit(_META_CHUNK_SEP, 1)[-1].isdigit()):
            base, suffix = key.rsplit(_META_CHUNK_SEP, 1)
            chunks.setdefault(base, []).append((int(suffix), value))
        else:
            merged[key] = value
    for base, items in chunks.items():
        if base not in merged:
            merged[base] = ""
        merged[base] += "".join(value for _n, value in sorted(items))
    return merged


def _v2_verify_meta(db: Session, wb, project_id: str) -> dict[str, str]:
    meta = _v2_meta(wb)
    if meta.get("protocol_id") != V2_PROTOCOL_ID or meta.get("template_version") != V2_TEMPLATE_VERSION:
        raise WorkbookError("template_version_mismatch", "工作簿版本已更新，请重新下载当前项目总表后再上传。")
    key_id = meta.get("metadata_hmac_key_id", "")
    verification_key = get_settings().maintenance_manifest_verification_keys().get(key_id)
    supplied_signature = meta.get("metadata_hmac", "")
    if (
        meta.get("metadata_hmac_algorithm") != V2_META_SIGNATURE_ALGORITHM
        or verification_key is None
        or not supplied_signature
        or not hmac.compare_digest(
            supplied_signature,
            _v2_metadata_signature(meta, verification_key),
        )
    ):
        raise WorkbookError(
            "template_signature_invalid",
            "工作簿元数据签名无效或已过期，请重新下载当前项目总表后再上传。",
        )
    if meta.get("project_id") != project_id:
        # 2026-08-23：带上工作簿真正所属的项目名——批量处理多项目时极易
        # 拿错文件，只说「不一致」用户不知道这表是谁的
        from app.models.maintenance_project import MaintenanceProject

        other = db.get(MaintenanceProject, meta.get("project_id"))
        other_name = other.display_name if other is not None else "未知项目"
        raise WorkbookError(
            "project_mismatch",
            f"这份工作簿属于项目「{other_name}」，请到该项目的面板上传；"
            f"或重新从当前项目下载后再改。")
    if meta.get("receipt_ledger_hash"):
        if (V2_SHEET_RETURN_LEDGER not in wb.sheetnames
                or _v2_readonly_sheet_hash(wb[V2_SHEET_RETURN_LEDGER]) != meta["receipt_ledger_hash"]):
            raise WorkbookError("readonly_field_changed", "返还收货台账为只读快照，不能修改或删除；请到页面更正收货记录")
    included = tuple(
        name.strip() for name in meta.get("included_sheets", "").split(",")
        if name.strip()
    )
    if not included:
        raise WorkbookError("template_version_mismatch", "V2 工作簿缺少 included_sheets 元数据")
    unknown = [name for name in included if name not in V2_ALL_SHEETS[:-1]]
    if unknown:
        raise WorkbookError("template_version_mismatch", "V2 工作簿 included_sheets 无效")
    missing = [name for name in included if name not in wb.sheetnames]
    if missing:
        raise WorkbookError("missing_sheet", f"V2 工作簿缺少工作表：{'、'.join(missing)}")
    try:
        workbook_revision = int(meta.get("workbook_revision", ""))
    except ValueError as exc:
        raise WorkbookError(
            "template_version_mismatch",
            "工作簿缺少有效的项目并发版本，请重新下载当前项目总表。",
        ) from exc
    workbook_data_version = meta.get("workbook_data_version", "")
    if (
        workbook_revision < 0
        or re.fullmatch(r"[0-9a-f]{64}", workbook_data_version) is None
    ):
        raise WorkbookError(
            "template_version_mismatch",
            "工作簿项目并发版本无效，请重新下载当前项目总表。",
        )
    return meta


def _encode_base_hashes(hashes: dict[str, str]) -> str:
    """行基线哈希图（entity_id -> sha256），用于缺行=作废的行级冲突判定。"""
    return ",".join(f"{eid}:{digest}" for eid, digest in sorted(hashes.items()))


def _decode_base_hashes(value: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for chunk in str(value or "").split(","):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        eid, digest = chunk.rsplit(":", 1)
        out[eid] = digest
    return out


def _encode_row_ids(ids) -> str:
    """导出时行ID全集（P1，Codex review #272）：缺行=作废只允许命中
    「导出时存在、上传时消失」的行；导出之后新导入的行天然豁免，
    应用后原样重传（幂等重试）也不受影响。"""
    return ",".join(str(i) for i in sorted(ids))


def _decode_row_ids(value: str | None) -> set[str]:
    if not value:
        return set()
    return {part for part in value.split(",") if part}
