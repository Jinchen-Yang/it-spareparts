"""全项目备件成本导入导出的签名基线。"""

from __future__ import annotations

import hashlib
import hmac
import json
from decimal import Decimal, InvalidOperation

from app.config import get_settings
from app.models.maintenance import FMaintenanceLine, MaintenanceManualCostOverride
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import _GLOBAL_COST_TOKEN_DOMAIN


def _global_cost_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)).quantize(Decimal("0.01")), "f")


def _global_cost_base_token(
    *,
    line: FMaintenanceLine,
    override: MaintenanceManualCostOverride | None,
    display_unit_cost_ex_tax: Decimal | None,
    display_unit_cost_inc_tax: Decimal | None,
    visible_reason: str | None,
) -> str:
    """Signed base snapshot used to reject stale concurrent global uploads."""

    payload = {
        "line_id": int(line.id),
        "override_version": override.version if override is not None else None,
        "override_active": override.active if override is not None else None,
        "unit_cost_ex_tax": _global_cost_decimal(display_unit_cost_ex_tax),
        "unit_cost_inc_tax": _global_cost_decimal(display_unit_cost_inc_tax),
        "reason": visible_reason or None,
    }
    payload_bytes = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    key_id, signing_key = get_settings().maintenance_manifest_signing_material()
    signature = hmac.new(
        signing_key,
        _GLOBAL_COST_TOKEN_DOMAIN + payload_bytes,
        hashlib.sha256,
    ).hexdigest()
    return json.dumps(
        {"key_id": key_id, "payload": payload, "signature": signature},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_global_cost_base_token(value, *, line_id: int, row_no: int) -> dict:
    try:
        envelope = json.loads(str(value))
        key_id = str(envelope["key_id"])
        payload = envelope["payload"]
        signature = str(envelope["signature"])
        if not isinstance(payload, dict) or int(payload["line_id"]) != line_id:
            raise ValueError("line mismatch")
        payload_bytes = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        verification_key = (
            get_settings().maintenance_manifest_verification_keys().get(key_id)
        )
        if verification_key is None:
            raise ValueError("unknown key")
        expected = hmac.new(
            verification_key,
            _GLOBAL_COST_TOKEN_DOMAIN + payload_bytes,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError("bad signature")
        raw_version = payload.get("override_version")
        version = None if raw_version is None else int(raw_version)
        if version is not None and version < 1:
            raise ValueError("bad version")
        raw_active = payload.get("override_active")
        if raw_active is not None and not isinstance(raw_active, bool):
            raise ValueError("bad active state")

        def _money(key: str) -> Decimal | None:
            raw = payload.get(key)
            return None if raw is None else Decimal(str(raw)).quantize(Decimal("0.01"))

        return {
            "override_version": version,
            "override_active": raw_active,
            "unit_cost_ex_tax": _money("unit_cost_ex_tax"),
            "unit_cost_inc_tax": _money("unit_cost_inc_tax"),
            "reason": str(payload["reason"]) if payload.get("reason") is not None else None,
        }
    except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError) as exc:
        raise WorkbookError(
            "invalid_concurrency_token",
            f"第 {row_no} 行并发校验信息无效，请重新下载全局备件表",
        ) from exc
