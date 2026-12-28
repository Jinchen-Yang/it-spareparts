"""有效商品资料投影：人工 > 只读主数据 > Excel > AI，参数逐键处理。"""

import json
from collections import Counter, defaultdict
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PN, SKU, ImportBatch, ImportRow
from app.services.catalog_display import catalog_search_text
from app.services.description_parser import parse_description
from app.services.pn import normalize_pn

CATALOG_FIELDS = ("brand", "manufacturer", "category_major", "category_minor", "summary")


def flatten(values: dict) -> dict:
    result = {key: value for key, value in values.items() if key in CATALOG_FIELDS}
    result.update({f"specs.{key}": value for key, value in values.get("specs", {}).items()})
    return result


def _unflatten(values: dict) -> dict:
    result = {key: value for key, value in values.items() if key in CATALOG_FIELDS}
    specs = {key[6:]: value for key, value in values.items() if key.startswith("specs.")}
    if specs:
        result["specs"] = specs
    return result


def _present(value):
    return value is not None and value != "" and value != {} and value != []


def _manual_values(pn: PN) -> dict:
    values = flatten(pn.manual_catalog or {})
    # 兼容上线前已经人工保护的字段，迁移后首次投影即记录其值（包括清空）。
    for key in pn.ai_field_revisions or {}:
        if key in CATALOG_FIELDS and key not in values:
            values[key] = getattr(pn, key)
        elif key == "specs":
            for name, value in (pn.specs or {}).items():
                values.setdefault(f"specs.{name}", value)
    return values


def record_manual_catalog_fields(pn: PN, changed_values: dict) -> None:
    """specs 中仅传实际变更键，删除键以 None 或空字符串传入，空值继续占据人工优先级。"""
    changes = flatten(changed_values)
    if not changes:
        return
    pn.manual_catalog = _unflatten({**_manual_values(pn), **deepcopy(changes)})
    pn.ai_revision = (pn.ai_revision or 0) + 1
    pn.ai_field_revisions = {
        **(pn.ai_field_revisions or {}),
        **dict.fromkeys(changes, pn.ai_revision),
    }


def forget_manual_catalog_fields(pn: PN, keys) -> None:
    """已写入主数据的字段交还 itsp 来源，同时清掉兼容旧数据的 ai_field_revisions。

    _manual_values 会从 ai_field_revisions 反推人工值；只删 manual_catalog
    会让已写穿的字段继续被旧保护记录重新加回人工优先级。
    """
    manual = deepcopy(pn.manual_catalog or {})
    specs = manual.get("specs") if isinstance(manual.get("specs"), dict) else None
    revisions = dict(pn.ai_field_revisions or {})
    dropped_spec = False
    for key in keys:
        if key.startswith("specs."):
            name = key[6:]
            if specs is not None:
                specs.pop(name, None)
            revisions.pop(key, None)
            dropped_spec = True
        else:
            manual.pop(key, None)
            revisions.pop(key, None)
    if specs is not None and not specs:
        manual.pop("specs", None)
    # 旧版只记录整组 "specs"：不清掉会重新保护刚写穿的参数键。
    if dropped_spec:
        revisions.pop("specs", None)
    pn.manual_catalog = manual
    pn.ai_field_revisions = revisions


def _excel_values(rows) -> tuple[dict, dict, list]:
    grouped = defaultdict(list)
    for row in rows:
        if row.description and row.description.strip():
            grouped[row.description.strip()].append(row)
    counts = defaultdict(Counter)
    raw_values = {}
    descriptions = []
    internal_conflicts = defaultdict(list)
    for raw, matching in sorted(grouped.items()):
        parsed = parse_description(raw)
        descriptions.append(
            {
                "description": raw,
                "parsed": parsed,
                "sources": [
                    {
                        "batch_id": str(row.batch_id),
                        "row_number": row.row_number,
                        "sheet": row.source_sheet,
                        "ordered_pn": row.ordered_pn,
                        "received_pn": row.received_pn,
                    }
                    for row in matching
                ],
            }
        )
        for key, value in flatten(parsed["fields"]).items():
            fingerprint = json.dumps(value, ensure_ascii=False, sort_keys=True)
            counts[key][fingerprint] += len(matching)
            raw_values[(key, fingerprint)] = value
        for key, values in parsed["conflicts"].items():
            internal_conflicts[key].extend(values)
    values, conflicts = {}, {}
    for key, options in counts.items():
        ranked = sorted(options, key=lambda value: (-options[value], value))
        if len(options) == 1 and key not in internal_conflicts:
            values[key] = raw_values[(key, ranked[0])]
        else:
            conflicts[key] = [
                {"value": raw_values[(key, item)], "source": "excel", "count": options[item]}
                for item in ranked
            ]
            # 仅摘要采用可追溯的代表原文；参数冲突保持未决，绝不覆盖为最后一行。
            if key == "summary":
                values[key] = raw_values[(key, ranked[0])]
    for key, options in internal_conflicts.items():
        conflicts.setdefault(key, []).extend(
            {"value": value, "source": "excel", "count": 1} for value in dict.fromkeys(options)
        )
        if key != "summary":
            values.pop(key, None)
    return values, conflicts, descriptions


def _project_catalog(pn: PN, rows) -> None:
    """纯内存字段投影：不查库、不 flush，只改 pn 的投影列并算检索文本。

    refresh_catalog 读完台账行后调用；目录导入的批量建号对零库存壳传空行，
    与 include_excel=False 的查询空集同口径，逐字段结果一致。
    """
    before = {
        **{key: getattr(pn, key) for key in CATALOG_FIELDS},
        "specs": deepcopy(pn.specs),
        "conflicts": deepcopy(pn.source_conflicts),
    }
    pn.ordered_pns = sorted(
        {normalize_pn(row.ordered_pn) for row in rows if normalize_pn(row.ordered_pn)}
    )
    excel, conflicts, descriptions = _excel_values(rows)
    pn.excel_descriptions = descriptions
    manual = _manual_values(pn)
    pn.manual_catalog = _unflatten(manual)
    snapshot = pn.itsp_snapshot or {}
    upstream = flatten(snapshot.get("fields", {})) if snapshot.get("status") == "exact" else {}
    if snapshot.get("status") in {
        "ambiguous",
        "alias",
        "merged",
        "mismatch",
        "needs_review",
        "inactive",
    }:
        conflicts["itsp_match"] = [{"source": "itsp", "status": snapshot["status"]}]
    ai = flatten(pn.ai_catalog or {})
    existing = flatten(
        {**{key: getattr(pn, key) for key in CATALOG_FIELDS}, "specs": pn.specs or {}}
    )
    # 没有来源记录的既有非空字段保留为历史资料；首次新导入的空对象不会产生此来源。
    # M1：itsp summary/description 都为空时上游不产出 summary，不能把 shop
    # 已有显示值清掉；把既有值按 legacy 保留，等上游出现非空简介再覆盖。
    legacy = {
        key: value
        for key, value in existing.items()
        if _present(value)
        and (
            key not in (pn.field_sources or {})
            or (pn.field_sources or {}).get(key, {}).get("source") == "legacy"
            or (key == "summary" and key not in upstream)
        )
    }
    selected, sources = {}, {}
    keys = set(CATALOG_FIELDS) | set(existing) | set(manual) | set(upstream) | set(excel) | set(ai)
    for key in sorted(keys):
        candidates = (
            ("manual", manual),
            ("itsp", upstream),
            ("excel", excel),
            ("legacy", legacy),
            ("ai", ai),
        )
        for source, data in candidates:
            if key not in data or (source != "manual" and not _present(data[key])):
                continue
            if source in {"legacy", "ai"} and key in conflicts:
                continue
            selected[key] = data[key]
            sources[key] = {"source": source, "value": deepcopy(data[key])}
            if source == "itsp":
                sources[key].update(
                    part_id=snapshot.get("part_id"), checked_at=snapshot.get("checked_at")
                )
                if key.startswith("specs."):
                    sources[key].update((snapshot.get("spec_details") or {}).get(key[6:], {}))
            if source == "ai":
                sources[key].update((pn.ai_catalog or {}).get("_sources", {}).get(key, {}))
            break
    for key in CATALOG_FIELDS:
        setattr(pn, key, selected.get(key, ""))
    pn.specs = {
        key[6:]: value
        for key, value in selected.items()
        if key.startswith("specs.") and _present(value)
    }
    pn.field_sources = sources
    pn.source_conflicts = conflicts
    pn.source = "itsp" if upstream else "self"
    if conflicts and pn.fill_status != "confirmed":
        pn.fill_status = "needs_review"
    after = {
        **{key: getattr(pn, key) for key in CATALOG_FIELDS},
        "specs": pn.specs,
        "conflicts": pn.source_conflicts,
    }
    if before != after:
        pn.catalog_revision = (pn.catalog_revision or 0) + 1
    refresh_search_text(pn)


def refresh_catalog(session: Session, pn: PN, *, include_excel: bool = True) -> None:
    """只读本地来源并重新投影，不发起外部请求；调用方持 PN 锁并负责提交。

    include_excel=False 只供调用方确证该 PN 不存在已应用台账行时使用（如
    目录导入刚建号的零库存壳）：跳过台账三表 join，投影结果与查询空集一致。
    台账查询靠会话 autoflush 可见未落库改动，这里不再额外 flush。
    """
    rows = (
        list(
            session.scalars(
                select(ImportRow)
                .join(SKU, SKU.id == ImportRow.sku_id)
                .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
                .where(SKU.pn_id == pn.id, ImportBatch.status == "applied")
                .order_by(ImportRow.batch_id, ImportRow.row_number)
            )
        )
        if include_excel
        else []
    )
    _project_catalog(pn, rows)


def refresh_search_text(pn: PN) -> None:
    """只纳入商品白名单，原始工作簿及人员、合同、来源附记不进入检索。"""
    fragments = [pn.pn_display, pn.pn_norm, *(pn.ordered_pns or [])]
    fragments.extend(str(getattr(pn, key) or "") for key in CATALOG_FIELDS)
    fragments.extend(
        f"{key} "
        + (
            json.dumps(value, ensure_ascii=False, sort_keys=True)
            if isinstance(value, (dict, list))
            else str(value)
        )
        for key, value in sorted((pn.specs or {}).items())
    )
    fragments.append(catalog_search_text(pn))
    fragments.extend(item["description"] for item in (pn.excel_descriptions or []))
    pn.search_text = " ".join(fragments)


def catalog_sources(pn: PN) -> dict:
    # 上游快照含仅供内部排序的销售聚合；对外只发布既有商品来源白名单。
    snapshot = pn.itsp_snapshot or {}
    public_snapshot = {
        key: snapshot[key]
        for key in (
            "status",
            "part_id",
            "pn",
            "upstream_updated_at",
            "needs_review",
            "fields",
            "spec_details",
            "checked_at",
            "attempted_at",
            "fetch_started_at",
            "error",
        )
        if key in snapshot
    }
    return {
        "field_sources": pn.field_sources or {},
        "source_conflicts": pn.source_conflicts or {},
        "excel_descriptions": pn.excel_descriptions or [],
        "itsp_snapshot": public_snapshot,
    }


def research_context(pn: PN) -> dict:
    """用于模型提示的白名单上下文；不包含任何 ImportRow、原始单元格或来源附记。"""
    sku_fields = {
        f"{sku.grade}_{key}": getattr(sku, key)
        for sku in pn.skus
        if sku.grade in {"good", "bad"}
        for key in ("title", "description")
    }
    return {
        "received_pn": pn.pn_display,
        "ordered_pns": list(pn.ordered_pns or []),
        "fields": {
            **{key: getattr(pn, key) for key in CATALOG_FIELDS},
            "specs": deepcopy(pn.specs or {}),
        },
        "sku_fields": sku_fields,
        "missing_fields": [
            key
            for key in CATALOG_FIELDS
            if not _present(getattr(pn, key))
            and key not in (pn.source_conflicts or {})
            and key not in _manual_values(pn)
        ]
        + [
            key
            for key, value in sku_fields.items()
            if not _present(value) and not (pn.ai_field_revisions or {}).get(key, 0)
        ],
        "conflicted_fields": sorted((pn.source_conflicts or {}).keys()),
    }
