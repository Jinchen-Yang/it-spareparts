"""页面人工登记领用（page_manual source）——受控领域命令。

业务协议先例 = 项目总表 06 人工领用（workbook-manual-v1）：用户录入的是明确
的人工业务事实（日期/接收人/PN/SN/数量/是否应返还），可独立于仓库发货引用
维护。本模块把同一协议搬进页面通道：

- source='page_manual'（诚实来源：页面人工登记，非 Excel 上传、非仓库发货）
- 状态映射 page-manual-v1，落库即 confirmed（与 06 人工新增同语义）
- 领用行不带 delivery_line_id → 天然不参与发货余额聚合，不伪造 delivery source
- 成本 = maintenance_consumption_cost 完整瀑布（需求单→采购→销售→缺价留空，
  绝不编造 0 价/库存）；PN 换绑清空行级手工价（证据属于旧备件，06 同款规则）
- 返还义务修正审计复用 maintenance_site_return_requirements（workbook 同款）
- create/patch 按 idempotency_key + 请求指纹比较回放；patch 带 version CAS；
  作废复用 operations.void_site_issue（2026-09-06 起对来源诚实开放）
- prod 不挡：这是明确的人工业务事实通道；被挡的是 direct_api 冒充与
  合成 adapter 确认（operations 内部闸门保持原样）
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart
from app.services.maintenance_issue_order_links import active_identity, demand_candidates_by_number, retained_source_line
from app.services import (
    maintenance_consumption_cost,
    maintenance_site_return_requirements as requirements,
)
from app.services.maintenance_site_issue_facts import (
    LegacySiteIssueEditContext,
    apply_locked_site_issue_edits,
)
from app.services.maintenance_project_operations import (
    MaintenanceOperationConflict,
    MaintenanceOperationError,
    MaintenanceOperationPermissionError,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
    _fact_audit,
    _lock_idempotency_key,
    _lock_project_for_fact_write,
    _qty,
    _required,
    _site_issue_request_fingerprint,
    site_issue_dict,
    bump_workbook_revision,
)

SOURCE = "page_manual"
STATUS_MAPPING_VERSION = "page-manual-v1"
LINE_LIMIT = 200
_DEMAND_NO_PATTERN_MAX = 64
# 与模型 Qty（Numeric(18,3)）/CHECK quantity < 1e12 对齐：quantize 后必须仍为
# 正数且落在值域内。0.0001 quantize 到 0.001 会变 0.000→非正；1e100 会让
# Decimal quantize 抛 InvalidOperation——都在这里统一拒绝，不冒 500。
_QUANTITY_QUANTUM = Decimal("0.001")
_QUANTITY_MAX_EXCLUSIVE = Decimal("1000000000000")


def _resolve_part(db: Session, part_id: int) -> DimPart:
    """页面登记只接受可选主档：merged 墓碑（应沿 merged_into_id 走新档）与
    治理排除档不得以旧身份落入领用与成本事实——与统一搜索可选规则一致。"""

    part = db.get(DimPart, part_id)
    if part is None:
        raise MaintenanceOperationError("备件不存在，请重新选择型号")
    if part.status == "merged":
        raise MaintenanceOperationError(
            "该型号已并入其他主档，请搜索并选择合并后的新型号"
        )
    if part.is_excluded:
        raise MaintenanceOperationError(
            "该型号已被治理排除，不能登记领用"
        )
    if not str(part.pn_std or "").strip():
        raise MaintenanceOperationError("备件缺少标准 PN，不能登记领用")
    return part


def _resolve_demand_identity(candidates, requested_id=None):
    identity = active_identity(candidates, requested_id)
    if not identity:
        if not candidates:
            raise MaintenanceOperationError("关联需求单不属于当前项目，请核对单号或留空")
        if not requested_id and len(candidates) > 1:
            raise MaintenanceOperationError("本项目有同号需求单，请从候选中明确选择")
        raise MaintenanceOperationError("关联需求单不属于当前项目、未生效或单号已变化，请核对单号或留空")
    return identity


def _bind_manual_lines(db, project_id, lines, existing_lines=None):
    for line in lines:
        existing = (existing_lines or {}).get(line.get("issue_line_id"))
        if existing:
            for field in line["omitted"]:
                if field != "demand_order_no" or not line.get("demand_order_id"):
                    line[field] = getattr(existing, field)
    candidates = demand_candidates_by_number(
        db, project_id, (line["demand_order_no"] for line in lines),
        unnumbered_ids=(line.get("demand_order_id") for line in lines if not line["demand_order_no"]),
    )
    for line in lines:
        number = line["demand_order_no"]
        requested_id = line.get("demand_order_id")
        existing = (existing_lines or {}).get(line.get("issue_line_id"))
        if existing and number == existing.demand_order_no and not requested_id and not line["detach_demand"]:
            # 全量回传旧表单只改数量时，不根据已被复用的单号重新挂接。
            line["source_order_id"] = existing.source_order_id
            line["source_line_id"] = existing.source_line_id
            line["demand_link_pending"] = existing.demand_link_pending
            continue
        line["source_order_id"] = (
            _resolve_demand_identity(candidates[number], requested_id) if number or requested_id else None
        )
        line["source_line_id"] = retained_source_line(db, existing, line["source_order_id"], line["part_id"])
        line["demand_link_pending"] = False


def _clean_demand_no(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if len(cleaned) > _DEMAND_NO_PATTERN_MAX:
        raise MaintenanceOperationError("关联需求单号过长")
    return cleaned


def _normalize_manual_lines(
    db: Session,
    *,
    lines: list[dict],
) -> list[dict]:
    """Normalize page-entered lines: PN identity by part_id, honest demand ref."""

    if not lines:
        raise MaintenanceOperationError("领用单至少需要一条明细")
    if len(lines) > LINE_LIMIT:
        raise MaintenanceOperationError(f"领用单最多允许 {LINE_LIMIT} 条明细")
    normalized: list[dict] = []
    for raw_line in lines:
        part_id = raw_line.get("part_id")
        if part_id is None:
            raise MaintenanceOperationError("每行都必须选择备件型号")
        part = _resolve_part(db, int(part_id))
        no_return = raw_line.get("no_return")
        if no_return is not None and not isinstance(no_return, bool):
            raise MaintenanceOperationError("是否应返还只能填是/否或留空")
        demand_no = _clean_demand_no(raw_line.get("demand_order_no"))
        quantity = raw_line.get("quantity")
        try:
            parsed = Decimal(str(quantity))
            if not parsed.is_finite():
                raise ArithmeticError
            quantized = parsed.quantize(_QUANTITY_QUANTUM)
        except (InvalidOperation, ArithmeticError, ValueError, TypeError) as exc:
            # 非有限（NaN/Inf）、超出 precision 的极大值：统一 400，不冒 500。
            raise MaintenanceOperationError(
                "领用数量必须是有效的正数（最多 3 位小数）"
            ) from exc
        if quantized <= 0 or quantized >= _QUANTITY_MAX_EXCLUSIVE:
            # 0.0001 → 0.000：quantize 后非正同样拒绝。
            raise MaintenanceOperationError(
                "领用数量必须是有效的正数（最多 3 位小数）"
            )
        normalized.append(
            {
                # PATCH 时前端显式携带既有行 id（无 id = 新建行）。绝不用
                # (part_id, SN) 猜对齐：同 PN 且无 SN 的多行会互相覆盖身份。
                "issue_line_id": (
                    str(raw_line["issue_line_id"]).strip()
                    if str(raw_line.get("issue_line_id") or "").strip()
                    else None
                ),
                "omitted": [key for key in ("no_return", "serial_number", "demand_order_no", "remark")
                            if key not in raw_line and raw_line.get("issue_line_id")],
                "part_id": part.id,
                "pn": part.pn_std,
                "quantity": quantized,
                "serial_number": (
                    str(raw_line["serial_number"]).strip()
                    if str(raw_line.get("serial_number") or "").strip()
                    else None
                ),
                "no_return": no_return,
                "demand_order_no": demand_no,
                "demand_order_id": _clean_demand_no(raw_line.get("demand_order_id")),
                # 旧表单回传 null 表示无显示单号。仅显式清空未编号关联时送空串。
                "detach_demand": raw_line.get("demand_order_no") == "" and not raw_line.get("demand_order_id"),
                "remark": (
                    str(raw_line["remark"]).strip()
                    if str(raw_line.get("remark") or "").strip()
                    else None
                ),
            }
        )
    return normalized


def _manual_lines_fingerprint_payload(
    *,
    issue_date: date | None,
    receiver: str | None,
    issued_by: str | None,
    site_location: str | None,
    lines: list[dict] | None,
    reason: str,
    issue_no: str | None = None,
) -> dict:
    return {
        "issue_date": issue_date.isoformat() if issue_date else None,
        "receiver": receiver,
        "issued_by": issued_by,
        "site_location": site_location,
        "issue_no": issue_no,
        "lines": (
            [
                {
                    "issue_line_id": line.get("issue_line_id"),
                    **({"omitted": line["omitted"]} if line.get("omitted") else {}),
                    "part_id": line["part_id"],
                    "pn": line["pn"],
                    "quantity": _qty(line["quantity"]),
                    "serial_number": line.get("serial_number"),
                    "no_return": line.get("no_return"),
                    "demand_order_no": "" if line["detach_demand"] else line.get("demand_order_no"),
                    **({"demand_order_id": line["demand_order_id"]} if line.get("demand_order_id") else {}),
                    "remark": line.get("remark"),
                }
                for line in lines
            ]
            if lines is not None
            else None
        ),
        "reason": reason,
    }


def _replay_or_conflict(
    db: Session,
    *,
    idempotency_key: str,
    project_id: str,
    request_fingerprint: str,
    actions: tuple[str, ...],
) -> dict | None:
    """Return the stored receipt when the same command already succeeded.

    A key reused with a different payload must fail closed (network-lost ACK
    must not duplicate; an edited payload must not ride the old key).
    """

    from app.models.maintenance_project_operations import (
        MaintenanceSiteIssueCommand,
    )

    row = db.scalar(
        select(MaintenanceSiteIssueCommand).where(
            MaintenanceSiteIssueCommand.idempotency_key == idempotency_key
        )
    )
    if row is None:
        return None
    if (
        row.action not in actions
        or row.project_id != project_id
        or row.request_fingerprint != request_fingerprint
    ):
        raise MaintenanceOperationConflict("幂等键已用于不同的人工领用操作")
    return {**row.response_json, "idempotent_replay": True}


def _record_command(
    db: Session,
    *,
    idempotency_key: str,
    action: str,
    issue_id: str,
    project_id: str,
    request_fingerprint: str,
    response: dict,
) -> None:
    from app.models.maintenance_project_operations import (
        MaintenanceSiteIssueCommand,
    )

    db.add(
        MaintenanceSiteIssueCommand(
            command_id=str(uuid4()),
            idempotency_key=idempotency_key,
            project_id=project_id,
            issue_id=issue_id,
            action=action,
            request_fingerprint=request_fingerprint,
            response_json=response,
        )
    )


def preview_manual_site_issue(
    db: Session,
    *,
    project_id: str,
    issue_date: date,
    receiver: str,
    issued_by: str,
    site_location: str,
    lines: list[dict],
) -> dict:
    """预览实际消耗与成本（clone 解析，不落库、不锁行、不记审计）。"""

    clean_receiver = _required(receiver, "接收人", 128)
    clean_issued_by = _required(issued_by, "发出人", 128)
    clean_location = _required(site_location, "现场位置", 256)
    normalized = _normalize_manual_lines(db, lines=lines)
    from app.models.maintenance_project import MaintenanceProject

    project = db.get(MaintenanceProject, project_id)
    if project is None:
        raise MaintenanceOperationError("项目不存在")

    requested_ids = [
        line["issue_line_id"] for line in normalized if line.get("issue_line_id")
    ]
    if len(set(requested_ids)) != len(requested_ids):
        raise MaintenanceOperationError("领用明细行不能在同一单中重复出现")
    existing_lines = {
        line.issue_line_id: line
        for line in db.scalars(
            select(MaintenanceSiteIssueLine)
            .join(
                MaintenanceSiteIssue,
                MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id,
            )
            .where(
                MaintenanceSiteIssueLine.issue_line_id.in_(requested_ids),
                MaintenanceSiteIssueLine.is_active.is_(True),
                MaintenanceSiteIssue.project_id == project_id,
                MaintenanceSiteIssue.source == SOURCE,
                MaintenanceSiteIssue.normalized_status.in_(["confirmed", "corrected"]),
            )
        )
    } if requested_ids else {}
    if set(existing_lines) != set(requested_ids):
        raise MaintenanceOperationError(
            "领用明细行不属于当前项目的有效人工登记单，请刷新后重试"
        )

    _bind_manual_lines(db, project_id, normalized, existing_lines)
    preview_lines: list[MaintenanceSiteIssueLine] = []
    preview_issue_id = f"preview:{uuid4()}"
    for line_no, requested in enumerate(normalized, start=1):
        existing = existing_lines.get(requested.get("issue_line_id"))
        # 与 PATCH 换绑规则一致：人工价格证据仅属于原型号，预览只复制到临时行。
        same_part = existing is not None and existing.part_id == requested["part_id"]
        preview_lines.append(
            MaintenanceSiteIssueLine(
                issue_line_id=f"preview:{uuid4()}",
                issue_id=preview_issue_id,
                line_no=line_no,
                part_id=requested["part_id"],
                pn=requested["pn"],
                quantity=requested["quantity"],
                serial_number=requested.get("serial_number"),
                demand_order_no=requested.get("demand_order_no"),
                source_order_id=requested["source_order_id"],
                remark=requested.get("remark"),
                no_return=requested.get("no_return"),
                manual_unit_cost=existing.manual_unit_cost if same_part else None,
                manual_unit_cost_inc_tax=(
                    existing.manual_unit_cost_inc_tax if same_part else None
                ),
                manual_evidence=existing.manual_evidence if same_part else None,
                reference_sample_ids=[],
                reference_sample_count=0,
                reference_samples=[],
                algorithm_version=maintenance_consumption_cost.ALGORITHM_VERSION,
                version=1,
            )
        )
    # 显式传只读项目上下文，让未落库的预览与保存使用相同需求价瀑布。
    # 临时单头/行都不加入 Session，预览不写事实或审计。
    try:
        maintenance_consumption_cost.resolve_lines(
            db, lines=[(issue_date, line) for line in preview_lines],
            preview_project_id=project_id,
        )
    except maintenance_consumption_cost.CostResolutionError as exc:
        raise MaintenanceOperationError(str(exc)) from exc
    from app.services.maintenance_project_operations import site_issue_line_dict

    return {
        "project_id": project_id,
        "issue_date": issue_date.isoformat(),
        "receiver": clean_receiver,
        "issued_by": clean_issued_by,
        "site_location": clean_location,
        "lines": [
            {**site_issue_line_dict(line), "cost_gap": line.cost_source is None}
            for line in preview_lines
        ],
        "inventory_effect": "none",
        "total_cost_ex_tax": _preview_total(preview_lines, "cost_amount_ex_tax"),
        "total_cost_inc_tax": _preview_total(preview_lines, "cost_amount_inc_tax"),
    }


def _preview_total(lines: list[MaintenanceSiteIssueLine], field: str) -> str | None:
    amounts = [getattr(line, field) for line in lines]
    if any(amount is None for amount in amounts):
        return None
    total = sum((Decimal(amount) for amount in amounts), Decimal("0.00"))
    return format(total, ".2f")


def create_manual_site_issue(
    db: Session,
    *,
    project_id: str,
    idempotency_key: str,
    issue_date: date,
    receiver: str,
    issued_by: str,
    site_location: str,
    lines: list[dict],
    reason: str,
    operated_by: str,
    issue_no: str | None = None,
) -> dict | None:
    """页面人工登记一张已确认领用单（06 人工领用同语义，source=page_manual）。"""

    clean_key = _required(idempotency_key, "幂等键", 128)
    if len(clean_key) < 8:
        raise MaintenanceOperationError("幂等键至少需要 8 个字符")
    clean_receiver = _required(receiver, "接收人", 128)
    clean_issued_by = _required(issued_by, "发出人", 128)
    clean_location = _required(site_location, "现场位置", 256)
    clean_reason = _required(reason, "操作原因", 1000)
    clean_issue_no = (
        _required(issue_no, "领用单号", 64) if issue_no is not None else None
    )
    normalized = _normalize_manual_lines(db, lines=lines)

    fingerprint_payload = _manual_lines_fingerprint_payload(
        issue_date=issue_date,
        receiver=clean_receiver,
        issued_by=clean_issued_by,
        site_location=clean_location,
        lines=normalized,
        reason=clean_reason,
        issue_no=clean_issue_no,
    )
    fingerprint = _site_issue_request_fingerprint(
        {"action": "create", "project_id": project_id, **fingerprint_payload}
    )
    _lock_idempotency_key(db, clean_key)
    replay = _replay_or_conflict(
        db,
        idempotency_key=clean_key,
        project_id=project_id,
        request_fingerprint=fingerprint,
        actions=("create",),
    )
    if replay is not None:
        return replay

    project = _lock_project_for_fact_write(db, project_id)
    if project is None:
        return None
    if not project.is_active:
        raise MaintenanceOperationError("项目主档已归档")

    issue_id = str(uuid4())
    final_issue_no = clean_issue_no or (
        f"LYR-{issue_date:%Y%m%d}-{uuid4().hex[:10].upper()}"
    )
    duplicate = db.scalar(
        select(MaintenanceSiteIssue.issue_id).where(
            MaintenanceSiteIssue.project_id == project_id,
            MaintenanceSiteIssue.issue_no == final_issue_no,
        )
    )
    if duplicate is not None:
        raise MaintenanceOperationConflict(
            "领用单号已被本项目使用，请换单号或留空自动生成"
        )

    _bind_manual_lines(db, project_id, normalized)
    saved_lines: list[MaintenanceSiteIssueLine] = []
    for line_no, requested in enumerate(normalized, start=1):
        saved_lines.append(
            MaintenanceSiteIssueLine(
                issue_line_id=str(uuid4()),
                issue_id=issue_id,
                line_no=line_no,
                part_id=requested["part_id"],
                pn=requested["pn"],
                quantity=requested["quantity"],
                serial_number=requested.get("serial_number"),
                demand_order_no=requested.get("demand_order_no"),
                source_order_id=requested["source_order_id"],
                remark=requested.get("remark"),
                no_return=requested.get("no_return"),
                is_active=True,
                manual_unit_cost=None,
                reference_sample_ids=[],
                reference_sample_count=0,
                reference_samples=[],
                algorithm_version=maintenance_consumption_cost.ALGORITHM_VERSION,
                version=1,
            )
        )
    row = MaintenanceSiteIssue(
        issue_id=issue_id,
        project_id=project_id,
        issue_no=final_issue_no,
        issue_date=issue_date,
        raw_status="已确认",
        status_mapping_state="mapped",
        normalized_status="confirmed",
        status_mapping_version=STATUS_MAPPING_VERSION,
        source=SOURCE,
        import_batch_id=None,
        idempotency_key=clean_key,
        request_fingerprint=fingerprint,
        receiver=clean_receiver,
        issued_by=clean_issued_by,
        site_location=clean_location,
        created_by=_required(operated_by, "操作人"),
        confirmed_at=datetime.now(UTC),
        version=1,
    )
    db.add(row)
    db.add_all(saved_lines)
    db.flush()
    try:
        maintenance_consumption_cost.resolve_lines(
            db, lines=[(issue_date, line) for line in saved_lines]
        )
    except maintenance_consumption_cost.CostResolutionError as exc:
        raise MaintenanceOperationError(str(exc)) from exc
    payload = site_issue_dict(row, saved_lines)
    payload["inventory_effect"] = "none"
    _fact_audit(
        db,
        project_id=project_id,
        entity_type="site_issue",
        entity_id=issue_id,
        action="create",
        before=None,
        after=payload,
        reason=clean_reason,
        operated_by=operated_by,
    )
    _record_command(
        db,
        idempotency_key=clean_key,
        action="create",
        issue_id=issue_id,
        project_id=project_id,
        request_fingerprint=fingerprint,
        response=payload,
    )
    bump_workbook_revision(db, project_id=project_id)
    db.flush()
    return payload


def _require_page_manual_issue(
    db: Session,
    *,
    issue: MaintenanceSiteIssue,
    project_id: str,
) -> None:
    if issue.project_id != project_id:
        raise MaintenanceOperationPermissionError("领用单不属于当前项目")
    if issue.source != SOURCE:
        raise MaintenanceOperationError(
            "该领用单不是页面人工登记单，请在原通道修改"
        )


def patch_manual_site_issue(
    db: Session,
    *,
    issue_id: str,
    project_id: str,
    version: int,
    idempotency_key: str,
    issue_date: date | None = None,
    issue_no: str | None = None,
    receiver: str | None = None,
    issued_by: str | None = None,
    site_location: str | None = None,
    lines: list[dict] | None = None,
    reason: str,
    operated_by: str,
) -> dict | None:
    """人工领用单更正：CAS + 幂等回放 + 行级重定价 + 返还义务修正审计。"""

    clean_key = _required(idempotency_key, "幂等键", 128)
    if len(clean_key) < 8:
        raise MaintenanceOperationError("幂等键至少需要 8 个字符")
    clean_reason = _required(reason, "操作原因", 1000)
    normalized_lines = (
        _normalize_manual_lines(db, lines=lines)
        if lines is not None
        else None
    )
    fingerprint_payload = _manual_lines_fingerprint_payload(
        issue_date=issue_date,
        receiver=receiver,
        issued_by=issued_by,
        site_location=site_location,
        lines=normalized_lines,
        reason=clean_reason,
        issue_no=issue_no,
    )
    fingerprint = _site_issue_request_fingerprint(
        {
            "action": "patch",
            "issue_id": issue_id,
            "project_id": project_id,
            "version": version,
            **fingerprint_payload,
        }
    )
    _lock_idempotency_key(db, clean_key)
    replay = _replay_or_conflict(
        db,
        idempotency_key=clean_key,
        project_id=project_id,
        request_fingerprint=fingerprint,
        actions=("update", "correct"),
    )
    if replay is not None:
        return replay

    project = _lock_project_for_fact_write(db, project_id)
    if project is None:
        return None
    if not project.is_active:
        raise MaintenanceOperationError("项目主档已归档")
    issue = db.scalar(
        select(MaintenanceSiteIssue)
        .where(MaintenanceSiteIssue.issue_id == issue_id)
        .with_for_update()
    )
    if issue is None:
        return None
    _require_page_manual_issue(db, issue=issue, project_id=project_id)
    if issue.version != version:
        raise MaintenanceOperationConflict("领用单版本已变化，请刷新后重试")
    if issue.normalized_status not in {"confirmed", "corrected"}:
        raise MaintenanceOperationConflict(
            "只有已确认/已更正的人工领用单可以继续更正"
        )

    old_lines = list(
        db.scalars(
            select(MaintenanceSiteIssueLine)
            .where(
                MaintenanceSiteIssueLine.issue_id == issue_id,
                MaintenanceSiteIssueLine.is_active.is_(True),
            )
            .order_by(MaintenanceSiteIssueLine.line_no)
            .with_for_update()
        )
    )
    if any(line.delivery_line_id for line in old_lines):
        raise MaintenanceOperationConflict("含发货关联明细的领用单不支持人工整单更正")
    requirement_before = {
        line.issue_line_id: requirements.snapshot(line) for line in old_lines
    }
    before = site_issue_dict(issue, old_lines)

    candidate_date = issue_date or issue.issue_date
    candidate_no = issue_no or issue.issue_no
    candidate_receiver = (
        _required(receiver, "接收人", 128) if receiver is not None else issue.receiver
    )
    candidate_issued_by = (
        _required(issued_by, "发出人", 128)
        if issued_by is not None
        else issue.issued_by
    )
    candidate_location = (
        _required(site_location, "现场位置", 256)
        if site_location is not None
        else issue.site_location
    )

    lines_changed = False
    pricing_entries: dict[str, tuple[date, MaintenanceSiteIssueLine]] = {}
    if normalized_lines is not None:
        # 行对齐只认显式 issue_line_id（前端保留已有行 id、新行无 id）。
        # 绝不用 (part_id, SN) 猜：同 PN 无 SN 的多行会互相顶替身份、
        # 把手工价证据转移/丢失。id 不属于本单 → 拒绝，不静默新建。
        old_by_id = {line.issue_line_id: line for line in old_lines}
        requested_ids = [
            line["issue_line_id"]
            for line in normalized_lines
            if line.get("issue_line_id")
        ]
        duplicate_ids = {
            line_id
            for line_id in requested_ids
            if requested_ids.count(line_id) > 1
        }
        if duplicate_ids:
            raise MaintenanceOperationError("领用明细行不能在同一单中重复出现")
        foreign = [line_id for line_id in requested_ids if line_id not in old_by_id]
        if foreign:
            raise MaintenanceOperationError(
                "领用明细行不属于本单，请刷新后重试"
            )
        _bind_manual_lines(db, project_id, normalized_lines, old_by_id)
        used_line_ids: set[str] = set()
        # 行号唯一约束覆盖本单全部历史行，软作废行的编号也不能复用。
        # 单头已加写锁，所有更正串行分配下一编号；身份校验仍仅接受有效行。
        next_line_no = (
            db.scalar(
                select(func.max(MaintenanceSiteIssueLine.line_no)).where(
                    MaintenanceSiteIssueLine.issue_id == issue_id,
                )
            ) or 0
        ) + 1
        surviving: list[MaintenanceSiteIssueLine] = []
        for requested in normalized_lines:
            line_id = requested.get("issue_line_id")
            existing = old_by_id.get(line_id) if line_id else None
            if existing is not None:
                used_line_ids.add(existing.issue_line_id)
                surviving.append(existing)
                patch = {key: requested.get(key) for key in (
                    "quantity", "no_return", "demand_order_no", "remark", "serial_number",
                    "source_order_id", "source_line_id", "demand_link_pending",
                )}
                if existing.part_id != requested["part_id"]:
                    patch.update(part_id=requested["part_id"], pn=requested["pn"])
                edited = apply_locked_site_issue_edits(
                    db, project=project, issue=issue,
                    line_changes={existing.issue_line_id: patch}, header_changes=None,
                    operated_by=operated_by, reason=clean_reason,
                    legacy_context=LegacySiteIssueEditContext("manual"),
                )
                lines_changed = edited.changed or lines_changed
                pricing_entries[existing.issue_line_id] = (candidate_date, existing)
            else:
                new_line = MaintenanceSiteIssueLine(
                    issue_line_id=str(uuid4()),
                    issue_id=issue_id,
                    line_no=next_line_no,
                    part_id=requested["part_id"],
                    pn=requested["pn"],
                    quantity=requested["quantity"],
                    serial_number=requested.get("serial_number"),
                    demand_order_no=requested.get("demand_order_no"),
                    source_order_id=requested["source_order_id"],
                    remark=requested.get("remark"),
                    no_return=requested.get("no_return"),
                    is_active=True,
                    manual_unit_cost=None,
                    reference_sample_ids=[],
                    reference_sample_count=0,
                    reference_samples=[],
                    algorithm_version=maintenance_consumption_cost.ALGORITHM_VERSION,
                    version=1,
                )
                next_line_no += 1
                db.add(new_line)
                surviving.append(new_line)
                lines_changed = True
                pricing_entries[new_line.issue_line_id] = (candidate_date, new_line)
        for line in old_lines:
            if line.issue_line_id not in used_line_ids:
                line.is_active = False
                # 软作废同样是行事实变化：bump version 让过期补价/编辑凭据失效。
                line.version += 1
                lines_changed = True
    # 日期变化影响取价窗口：所有行重算（无 lines 提交时也要做）。
    metadata_changed = (
        candidate_date != issue.issue_date
        or candidate_no != issue.issue_no
        or candidate_receiver != issue.receiver
        or candidate_issued_by != issue.issued_by
        or candidate_location != issue.site_location
    )
    if not (lines_changed or metadata_changed):
        raise MaintenanceOperationError("领用单业务内容没有变化")
    if candidate_no != issue.issue_no:
        duplicate = db.scalar(
            select(MaintenanceSiteIssue.issue_id).where(
                MaintenanceSiteIssue.project_id == project_id,
                MaintenanceSiteIssue.issue_no == candidate_no,
                MaintenanceSiteIssue.issue_id != issue_id,
            )
        )
        if duplicate is not None:
            raise MaintenanceOperationConflict(
                "领用单号已被本项目另一张领用单使用"
            )
    if normalized_lines is None:
        pricing_entries = {
            line.issue_line_id: (candidate_date, line) for line in old_lines
        } if candidate_date != issue.issue_date else {}

    if pricing_entries:
        try:
            cost_before = {
                line.issue_line_id: (
                    line.cost_source,
                    line.unit_cost_ex_tax,
                )
                for _d, line in pricing_entries.values()
            }
            maintenance_consumption_cost.resolve_lines(
                db, lines=list(pricing_entries.values())
            )
            # 取价结果变化的行同样 bump line.version：成本证据变了，按
            # line.version 做 CAS 的下游（fill_manual_cost）必须看到新版本。
            for line in pricing_entries.values():
                target = line[1]
                if cost_before.get(target.issue_line_id) != (
                    target.cost_source,
                    target.unit_cost_ex_tax,
                ):
                    target.version += 1
        except maintenance_consumption_cost.CostResolutionError as exc:
            raise MaintenanceOperationError(str(exc)) from exc

    apply_locked_site_issue_edits(
        db, project=project, issue=issue, line_changes={}, header_changes=None,
        operated_by=operated_by, reason=clean_reason,
        legacy_context=LegacySiteIssueEditContext("manual", requirement_before),
    )

    apply_locked_site_issue_edits(
        db, project=project, issue=issue, line_changes={},
        operated_by=operated_by, reason=clean_reason,
        legacy_context=LegacySiteIssueEditContext("manual"),
        header_changes={
            "issue_date": candidate_date, "issue_no": candidate_no,
            "receiver": candidate_receiver, "issued_by": candidate_issued_by,
            "site_location": candidate_location,
        },
    )
    issue.raw_status = "corrected"
    issue.normalized_status = "corrected"
    issue.status_mapping_version = STATUS_MAPPING_VERSION
    issue.corrected_at = datetime.now(UTC)
    issue.version += 1
    db.flush()
    surviving = list(
        db.scalars(
            select(MaintenanceSiteIssueLine)
            .where(
                MaintenanceSiteIssueLine.issue_id == issue_id,
                MaintenanceSiteIssueLine.is_active.is_(True),
            )
            .order_by(MaintenanceSiteIssueLine.line_no)
        )
    )
    response = {
        **site_issue_dict(issue, surviving),
        "inventory_effect": "none",
        "idempotent_replay": False,
    }
    _fact_audit(
        db,
        project_id=project_id,
        entity_type="site_issue",
        entity_id=issue_id,
        action="correct",
        before=before,
        after=response,
        reason=clean_reason,
        operated_by=operated_by,
    )
    _record_command(
        db,
        idempotency_key=clean_key,
        action="correct",
        issue_id=issue_id,
        project_id=project_id,
        request_fingerprint=fingerprint,
        response=response,
    )
    bump_workbook_revision(db, project_id=project_id)
    db.flush()
    return response
