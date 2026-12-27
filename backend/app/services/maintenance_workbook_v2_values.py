"""项目总表 V2 单元格转换、行级指纹和签名基线。"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from openpyxl.utils.datetime import WINDOWS_EPOCH, from_excel

from app.config import get_settings
from app.services import maintenance_field_protection as field_protection
from app.services.maintenance_expense_collection_workbook import WorkbookError


# 行级基线令牌域（2.7.0）：把每行可编辑字段的导出值签进隐藏列，上传侧据此做
# 三路合并（用户值 vs 导出基线 vs 服务端现值），取代整本 revision 作废。
_V2_ROW_BASE_DOMAIN = b"ITDATA_MAINT_MASTER_ROW_BASE_V1\x00"


def _v2_hash_value(value) -> str:
    """哈希输入归一化：Excel 往返后 Decimal 变 float、date 变 datetime，
    直接 json 序列化会导致导出侧与解析侧哈希不一致（checkpoint 潜伏 bug）。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float, Decimal)):
        return format(Decimal(str(value)).normalize(), "f")
    return str(value)


def _v2_hash(values: list[object]) -> str:
    return hashlib.sha256(json.dumps(
        [_v2_hash_value(v) for v in values],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _v2_row_base_token(
    *, sheet: str, entity_id, values: dict[str, object]
) -> str:
    """行级签名基线（2.7.0）：该行可编辑字段的导出值快照 + HMAC。

    与全局表 ``_global_cost_base_token`` 同一模式（域分隔 + 规范 JSON），
    供上传侧三路合并区分「用户改的」与「文件里带出来的导出旧值」。
    """
    payload = {
        "sheet": sheet,
        "entity": str(entity_id),
        "base": {
            str(name): _v2_hash_value(values.get(name)) for name in sorted(values)
        },
    }
    payload_bytes = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    key_id, signing_key = get_settings().maintenance_manifest_signing_material()
    signature = hmac.new(
        signing_key, _V2_ROW_BASE_DOMAIN + payload_bytes, hashlib.sha256
    ).hexdigest()
    return json.dumps(
        {"key_id": key_id, "payload": payload, "signature": signature},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _parse_v2_row_base_token(
    value, *, sheet: str, entity_id, row_no: int
) -> dict[str, str]:
    try:
        envelope = json.loads(str(value))
        key_id = str(envelope["key_id"])
        payload = envelope["payload"]
        signature = str(envelope["signature"])
        if (
            not isinstance(payload, dict)
            or payload.get("sheet") != sheet
            or str(payload.get("entity")) != str(entity_id)
        ):
            raise ValueError("row mismatch")
        payload_bytes = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        verification_key = (
            get_settings().maintenance_manifest_verification_keys().get(key_id)
        )
        if verification_key is None:
            raise ValueError("unknown key")
        expected = hmac.new(
            verification_key, _V2_ROW_BASE_DOMAIN + payload_bytes, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError("bad signature")
        base = payload.get("base")
        if not isinstance(base, dict):
            raise ValueError("bad base")
        return {str(k): ("" if v is None else str(v)) for k, v in base.items()}
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise WorkbookError(
            "invalid_concurrency_token",
            f"第 {row_no} 行基线令牌无效或与实体不匹配，请重新下载当前项目总表（2.7.0）",
        ) from exc


def _v2_row_base_hash(values: dict[str, object], fields: tuple[str, ...]) -> str:
    """行级基线哈希（进 99_元数据）：缺行=作废时判定「服务端该行是否已变」。"""
    return _v2_hash([_v2_hash_value(values.get(name)) for name in fields])


def _v2_date(value, *, row_no: int, label: str, epoch: datetime = WINDOWS_EPOCH) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        # WPS/Excel copy-paste can discard the date style while retaining the
        # serial. Use the workbook's epoch, never Unix time or the current year.
        try:
            if not Decimal(str(value)).is_finite() or value < 1:
                raise ValueError
            converted = from_excel(float(value), epoch=epoch)
            if isinstance(converted, datetime):
                return converted.date()
        except (ValueError, OverflowError, InvalidOperation):
            pass
        raise WorkbookError("invalid_date", f"第 {row_no} 行{label}日期序列值无效：{value!r}")
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m"):
        try:
            parsed = datetime.strptime(raw, fmt).date()
            return parsed.replace(day=1) if fmt == "%Y-%m" else parsed
        except ValueError:
            continue
    raise WorkbookError("invalid_date", f"第 {row_no} 行{label}日期格式无效")


def _v2_decimal(
    value,
    *,
    row_no: int,
    label: str,
    required: bool = False,
    allow_negative: bool = False,
    demand_quantity: bool = False,
) -> Decimal | None:
    if value in (None, ""):
        if required:
            raise WorkbookError("missing_amount", f"第 {row_no} 行{label}不能为空")
        return None
    try:
        parsed = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise WorkbookError("invalid_amount", f"第 {row_no} 行{label}不是合法数字")
    normalized = (
        field_protection.normalized_value("qty", parsed) if demand_quantity
        else parsed.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    if (
        not normalized.is_finite()
        or abs(normalized) >= Decimal("1000000000000")
        or (normalized < 0 and not allow_negative)
    ):
        raise WorkbookError("invalid_amount", f"第 {row_no} 行{label}超出允许范围")
    return normalized


def _cell(row, index: dict[str, int], name: str):
    return row[index[name]] if name in index and index[name] < len(row) else None
