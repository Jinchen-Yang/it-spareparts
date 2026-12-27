"""资料完整度实时派生；图片失败、任务完成状态都不能代替字段核对。"""

import json
import re
from copy import deepcopy
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import and_, case, cast, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB, distinct_on

from app.catalog_task_models import CatalogFieldAudit, CatalogTask
from app.models import PN, SKU, User, now_utc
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
# 与 0021 的 catalog_space 一致；只修剪两端，不逐字符转换整段商品描述。
TEXT_WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def upstream_review_condition():
    """上游 needs_review 的 SQL 真值：与冲突谓词同一 JSON 真假值语义。

    字符串 "false" 等也是 Python bool() 真值，不能强转 SQL boolean；
    缺键或脏值返回 False，不抛错。待办默认人口与缺项冲突共用此判定。
    """
    review = PN.itsp_snapshot["needs_review"]
    false_values = [
        cast(literal(value), JSONB) for value in ("null", "false", "0", '""', "[]", "{}")
    ]
    return func.coalesce(review.not_in(false_values), False)


def completeness_conditions():
    """SQL 筛选与逐项显示共用规则；只对最终页计算完整中文缺项。

    JSON 的 present 由迁移中纯函数处理，保留嵌套 value、布尔值和人工空值语义。
    本函数返回缺项/冲突谓词，调用者在 COUNT、分页和导出前使用。
    """

    def present_text(value):
        # 这些列都是文本，无需 JSON 往返或递归校验。占位值没有内部空白，
        # fold 不改变字符数；多取一字可保证 "unknown 产品" 不被截成占位值。
        prefix = func.left(func.btrim(value, TEXT_WHITESPACE), max(map(len, UNKNOWN)) + 1)
        return func.coalesce(func.catalog_ascii_fold(prefix).not_in(sorted(UNKNOWN)), False)

    missing = [~present_text(getattr(PN, name)) for name in ("brand", "category_major", "summary")]
    for grade in ("good", "bad"):
        missing.append(
            ~exists(
                select(SKU.id).where(
                    SKU.pn_id == PN.id,
                    SKU.grade == grade,
                    present_text(SKU.title),
                    present_text(SKU.description),
                )
            )
        )
    category = PN.category_major + literal(" ") + PN.category_minor
    english_category = func.catalog_word_text(category).collate("C")
    rule = case(
        (
            or_(
                category.op("~")("处理器"),
                english_category.op("~")(r"(^|[^a-z0-9_])(cpu|processor|processors)($|[^a-z0-9_])"),
            ),
            "cpu",
        ),
        (
            or_(
                category.op("~")("内存"),
                english_category.op("~")(r"(^|[^a-z0-9_])(memory|ram|dimm)($|[^a-z0-9_])"),
            ),
            "memory",
        ),
        (
            or_(
                category.op("~")("硬盘|固态"),
                english_category.op("~")(r"(^|[^a-z0-9_])(hdd|ssd|disk|hard drive)($|[^a-z0-9_])"),
            ),
            "disk",
        ),
        else_="general",
    )
    raw_specs = (
        func.jsonb_each(PN.specs)
        .table_valued("key", "value", with_ordinality="position")
        .render_derived()
    )
    normalized = func.catalog_spec_key(raw_specs.c.key)
    # 与详情的字典归一一致：同一规范键保留持久JSONB遍历顺序最后一项。
    specs = (
        select(normalized.label("normalized"), raw_specs.c.value)
        .ext(distinct_on(normalized))
        .order_by(normalized, raw_specs.c.position.desc())
        .correlate(PN)
        .lateral()
    )
    parameter_missing = {}
    for category_rule, requirements in RULES.items():
        required_missing = []
        for label, aliases in requirements:
            valid = exists(
                select(literal(1))
                .select_from(specs)
                .where(
                    specs.c.normalized.in_([key(alias) for alias in aliases]),
                    func.catalog_parameter_valid(label, cast(specs.c.value, JSONB)),
                )
            )
            required_missing.append(~valid)
        parameter_missing[category_rule] = or_(*required_missing)
    # 简单CASE每行只计算一次类目，避免8个参数重复执行完整Unicode类目规则。
    missing.append(case(parameter_missing, value=rule, else_=False))
    conflicts = func.jsonb_object_keys(PN.source_conflicts).table_valued("field").render_derived()
    manual = PN.manual_catalog
    conflict = exists(
        select(literal(1))
        .select_from(conflicts)
        .where(
            ~or_(
                and_(
                    conflicts.c.field.in_(
                        ["brand", "manufacturer", "category_major", "category_minor", "summary"]
                    ),
                    manual.op("?")(conflicts.c.field),
                ),
                and_(
                    conflicts.c.field.startswith("specs."),
                    func.coalesce(
                        manual["specs"].op("?")(func.substr(conflicts.c.field, 7)), False
                    ),
                ),
            )
        )
    )
    conflict = or_(conflict, upstream_review_condition())
    return or_(*missing), conflict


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
    def decimal_text(number):
        # 与JSONB数值的固定十进制文本一致，避免1e-06等科学记数改变校验结果。
        if isinstance(number, (int, float, Decimal)) and not isinstance(number, bool):
            return format(Decimal(str(number)), "f")
        return str(number)

    if isinstance(value, dict):
        return f"{decimal_text(value.get('value', ''))} {value.get('unit') or ''}".strip()
    return decimal_text(value).strip()


def valid_parameter(label, value):
    if not present(value):
        return False
    text = value_text(value)
    if label == "核数":
        return bool(re.fullmatch(r"[1-9]\d*(?:\.0+)?\s*(?:核(?:心)?|cores?)?", text, re.I))
    if label == "容量":
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:[KMGTPE]i?B|兆|吉字节|太字节)", text, re.I)
        return bool(match and Decimal(match[1]) > 0)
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
    raw_specs = getattr(pn, "specs_validation_text", None)
    specs_values = json.loads(raw_specs, parse_float=Decimal) if raw_specs else pn.specs or {}
    specs = {key(name): (name, value) for name, value in specs_values.items()}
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
