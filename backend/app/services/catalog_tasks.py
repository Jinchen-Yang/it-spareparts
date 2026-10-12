"""资料完整度实时派生；图片失败、任务完成状态都不能代替字段核对。"""

import re
from copy import deepcopy

from fastapi import HTTPException

from app.catalog_task_models import CatalogFieldAudit, CatalogTask
from app.models import User, now_utc
from app.services.catalog import flatten

LABELS = {
    "brand": "品牌",
    "category_major": "品类",
    "summary": "商品简介",
    "good_title": "好件标题",
    "good_description": "好件描述",
    "bad_title": "坏件标题",
    "bad_description": "坏件描述",
}
RULES = {
    "cpu": [
        ("核数", ("核数", "核心数", "cores", "cpu_cores", "core_count", "number_of_cores")),
        ("插槽", ("插槽", "socket", "cpu_socket", "socket_type")),
    ],
    "memory": [
        ("容量", ("容量", "capacity", "memory_capacity")),
        ("内存代际", ("内存代际", "代际", "generation", "memory_type")),
        ("频率", ("频率", "frequency", "speed", "速度等级", "clock_speed")),
    ],
    "disk": [
        ("容量", ("容量", "capacity", "storage_capacity")),
        ("接口", ("接口", "interface")),
        ("尺寸", ("尺寸", "form_factor", "formfactor")),
    ],
}
UNKNOWN = {"", "-", "--", "未知", "待填", "待确认", "unknown", "n/a", "null", "none"}


def key(value):
    return re.sub(r"[\s_-]+", "", str(value)).casefold()


def present(value):
    if isinstance(value, dict):
        return present(value.get("value"))
    return (
        value is not None
        and not isinstance(value, (bool, list))
        and str(value).strip().casefold() not in UNKNOWN
    )


def value_text(value):
    return (
        f"{value.get('value', '')} {value.get('unit', '')}".strip()
        if isinstance(value, dict)
        else str(value).strip()
    )


def valid_parameter(label, value):
    if not present(value):
        return False
    text = value_text(value)
    if label == "核数":
        return bool(re.fullmatch(r"[1-9]\d*(?:\.0+)?\s*(?:核(?:心)?|cores?)?", text, re.I))
    if label == "容量":
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:[KMGTPE]i?B|兆|吉字节|太字节)", text, re.I)
        return bool(match and float(match[1]) > 0)
    if label == "内存代际":
        return bool(re.search(r"\b(?:LP)?DDR[2-6]\b", text, re.I))
    if label == "频率":
        return bool(re.search(r"\d+(?:\.\d+)?\s*(?:[GMK]HZ|MT/S|MTS|兆赫)", text, re.I))
    if label == "尺寸":
        return bool(
            re.search(
                r"\d+(?:\.\d+)?\s*(?:英寸|inch(?:es)?|[\"″])|\b(?:M\.2|U\.2|SFF|LFF)\b", text, re.I
            )
        )
    return True


def completeness(pn):
    category = f"{pn.category_major} {pn.category_minor}".strip()
    if re.search(r"处理器|\b(?:CPU|processor|processors)\b", category, re.I):
        rule = "cpu"
    elif re.search(r"内存|\b(?:memory|RAM|DIMM)\b", category, re.I):
        rule = "memory"
    elif re.search(r"硬盘|固态|\b(?:HDD|SSD|disk|hard drive)\b", category, re.I):
        rule = "disk"
    else:
        rule = "general"
    values = {name: getattr(pn, name) for name in ("brand", "category_major", "summary")}
    values.update(
        {
            f"{sku.grade}_{name}": getattr(sku, name)
            for sku in pn.skus
            for name in ("title", "description")
        }
    )
    manual = flatten(pn.manual_catalog or {})
    missing = []

    def add(name, label, reason="missing", aliases=()):
        protected = {key(name), *(key(f"specs.{alias}") for alias in aliases)}
        if any(
            key(field) in protected and not present(value) for field, value in manual.items()
        ) or (
            reason == "missing"
            and protected.intersection(key(field) for field in (pn.ai_field_revisions or {}))
        ):
            reason = "manual_empty"
        missing.append(
            {
                "field": name,
                "label": label,
                "reason": reason,
                "source": (pn.field_sources or {}).get(name, {}).get("source"),
            }
        )

    for name, label in LABELS.items():
        if not present(values.get(name)):
            add(name, label)
    specs = {key(name): (name, value) for name, value in (pn.specs or {}).items()}
    for label, aliases in RULES.get(rule, []):
        candidates = [specs[key(name)] for name in aliases if key(name) in specs]
        if not any(valid_parameter(label, value) for _, value in candidates):
            add(
                "specs." + label,
                label,
                "invalid_or_missing_unit" if candidates else "missing",
                aliases,
            )
    conflicts = [
        {
            "field": name,
            "label": LABELS.get(name, name.removeprefix("specs.")),
            "reason": "source_conflict",
        }
        for name in sorted(pn.source_conflicts or {})
        if name not in manual
    ]
    if (pn.itsp_snapshot or {}).get("needs_review"):
        conflicts.append(
            {"field": "itsp_review", "label": "上游资料待核对", "reason": "upstream_review"}
        )
    return {
        "complete": not missing and not conflicts,
        "rule": rule,
        "missing_fields": missing,
        "conflicts": conflicts,
    }


def ensure_task(session, pn):
    task = session.get(CatalogTask, pn.id)
    if task is None:
        task = CatalogTask(pn_id=pn.id, revision=0, updated_at=now_utc())
        session.add(task)
    return task


def assign(session, pn, actor_id, assignee_id, expected_revision):
    task = ensure_task(session, pn)
    if task.revision != expected_revision:
        raise HTTPException(409, "负责人已变更，请刷新待办后重新核对")
    if assignee_id is not None:
        user = session.get(User, assignee_id)
        if user is None or not user.active:
            raise HTTPException(409, "该员工已停用或不存在")
    if task.assignee_id != assignee_id:
        before = task.assignee_id
        task.assignee_id = assignee_id
        task.revision += 1
        task.updated_by = actor_id
        task.updated_at = now_utc()
        session.add(
            CatalogFieldAudit(
                pn_id=pn.id,
                actor_id=actor_id,
                field="assignee_id",
                before={"value": str(before) if before else None},
                after={"value": str(assignee_id) if assignee_id else None},
                catalog_revision=pn.catalog_revision,
                created_at=now_utc(),
            )
        )
    return task


def record_edits(session, pn, actor_id, before, changes):
    for name, after in changes.items():
        session.add(
            CatalogFieldAudit(
                pn_id=pn.id,
                actor_id=actor_id,
                field=name,
                before={"value": deepcopy(before.get(name))},
                after={"value": deepcopy(after)},
                catalog_revision=pn.catalog_revision,
                created_at=now_utc(),
            )
        )
