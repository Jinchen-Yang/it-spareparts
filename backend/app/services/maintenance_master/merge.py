"""V2 编辑冲突、行级基线和未匹配料号的收集。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.plans import V2RowGuard
from app.services.maintenance_master.values import _exact_part_for_pn
from app.services.maintenance_workbook_v2_values import _cell, _v2_hash_value, _v2_row_base_hash


class _V2MergeContext:
    """validate 期间收集三路合并结果（冲突/变更/接管/PN 解析明细）。"""

    def __init__(self, *, force_takeover: bool) -> None:
        self.force_takeover = force_takeover
        self.changes: list[dict] = []
        self.conflicts: list[dict] = []
        self.overridden: list[dict] = []
        # 2026-09-03：手工新增行的 PN 柔性解析——成功规范化记入 warnings，
        # 失败批量收集（不再首错即断），validate 汇总一次性报全量。
        self.warnings: list[str] = []
        self.unresolved_pns: dict[str, list[int]] = {}
        self.guards: list[V2RowGuard] = []
        # D-02 唯一保留的拒绝：作废优先。用户改到的行/身份在服务端已作废，
        # 该行不进写集合、也不整本拒绝——记一条行级回执，其余行照常应用。
        self.voided_rows: list[dict] = []
        self.site_header_intents: list[dict] = []
        self.site_issue_rows: dict[str, list[int]] = {}

    def note_unresolved_pn(self, pn: str, row_no: int) -> None:
        self.unresolved_pns.setdefault(pn, []).append(row_no)

    def record_voided_row(
        self, *, sheet: str, row_no: int, row_label: str, entity_id,
        voided_by: str, voided_at: datetime | None, message: str,
    ) -> None:
        """登记「该行已被 xxx 作废，修改未生效」（D-02），不阻断其余行。"""
        self.voided_rows.append({
            "sheet": sheet, "row": row_label, "row_no": row_no,
            "entity_id": str(entity_id), "field": "（整行）",
            "reason": "row_voided", "voided_by": voided_by,
            "voided_at": voided_at.isoformat() if voided_at else None,
            "message": message,
        })
        self.warnings.append(message)

    def record(
        self, *, sheet: str, row_label: str, entity_id, field: str,
        old: str, new: str, conflict: bool, base: str = "",
    ) -> None:
        entry = {
            "sheet": sheet, "row": row_label, "entity_id": str(entity_id),
            "field": field, "old": old or "", "new": new or "",
        }
        if conflict:
            # 三值对照：base=导出基线 / old=服务端现值 / new=本次上传值。
            # force_takeover 时冲突当场解决：不进 conflicts（放行 apply），
            # 落 overridden 留痕并计入 changes。
            if self.force_takeover:
                enriched = {**entry, "base": base or ""}
                self.overridden.append(enriched)
                self.changes.append({**enriched, "overridden": True})
            else:
                self.conflicts.append({
                    **entry, "base": base or "",
                    "reason": "server_changed_since_export"})
        else:
            self.changes.append({**entry, "overridden": False})

    def guard(self, *, sheet: str, entity_id, row_label: str,
              values: dict, fields: tuple[str, ...]) -> None:
        """记下这一行在 validate 时刻的服务端指纹。

        只给**结局已定且会进入写集合**的行发指纹（合并判定为触碰、显式作废、
        缺行=作废）。未触碰行不写、也不在 _v2_assert_entity_scope 的加锁集合里，
        给它们发指纹会让「项目里任何一行被人改过就整本 409」——那是 2.7.0
        明确废掉的整本硬拒。
        """

        self.guards.append(V2RowGuard(
            sheet=sheet, entity_id=str(entity_id), row_label=row_label,
            digest=_v2_row_base_hash(values, fields), fields=fields))

    def record_row_conflict(
        self, *, sheet: str, row_label: str, entity_id, action: str,
    ) -> bool:
        """整行级冲突（删除行/作废行但服务端该行已变）。返回是否放行。"""
        entry = {
            "sheet": sheet, "row": row_label, "entity_id": str(entity_id),
            "field": "（整行）", "old": "", "new": action,
        }
        if self.force_takeover:
            self.overridden.append(dict(entry))
            return True
        self.conflicts.append({
            **entry, "reason": "server_changed_since_export"})
        return False


def _resolve_part_flexible(
    db: Session, pn_raw: str, *, row_no: int, sheet: str,
    merge: "_V2MergeContext",
) -> DimPart:
    """手工新增行的 PN 柔性解析（2026-09-03，中国电信云 1028 行实录教训）。

    依次尝试：精确（含别名）→ 空格归一 → 纯数字补前导零（华为/中兴货号
    6200288→06200288 实测）→ PN+WWN/固件号粘连取首段（首段须 ≥6 位且含
    数字，防描述性文本误中）。命中规范化路径记 warning；全部失败则记入
    批量收集器，validate 结束一次性报全量（不再首错即断——客户源数据
    一次几十个杂 PN，逐个报错要循环上传几十次）。
    """
    pn = str(pn_raw or "").strip()
    part = _exact_part_for_pn(db, pn)
    if part is not None:
        return part

    collapsed = " ".join(pn.split())
    if collapsed != pn:
        part = _exact_part_for_pn(db, collapsed)
        if part is not None:
            merge.warnings.append(
                f"{sheet}第 {row_no} 行 PN 空格已归一：{pn!r} → {part.pn_std}")
            return part

    if pn.isdigit():
        part = _exact_part_for_pn(db, "0" + pn)
        if part is not None:
            merge.warnings.append(
                f"{sheet}第 {row_no} 行货号已补前导零：{pn} → {part.pn_std}")
            return part

    first_token = collapsed.split(" ")[0] if " " in collapsed else ""
    if (len(first_token) >= 6 and any(ch.isdigit() for ch in first_token)
            and first_token.upper() == first_token):
        part = _exact_part_for_pn(db, first_token)
        if part is not None:
            merge.warnings.append(
                f"{sheet}第 {row_no} 行 PN 含粘连后缀已取标准段：{pn!r} → {part.pn_std}")
            return part

    merge.note_unresolved_pn(pn, row_no)
    return _exact_part_for_pn(db, pn)  # None；真正报错在 validate 汇总


def _unmatched_pn_error(
    db: Session, merge: "_V2MergeContext", *, full: bool = False,
) -> "WorkbookError | None":
    if not merge.unresolved_pns:
        return None
    lines = []
    for pn, rows in sorted(merge.unresolved_pns.items()):
        suggestions = ", ".join(
            value for value in db.scalars(
                select(DimPart.pn_std).where(
                    DimPart.pn_std.ilike(f"%{pn[:18]}%"),
                    DimPart.status != "merged",
                ).limit(3)
            ).all()
        ) if len(pn) >= 4 else ""
        suffix = f"（相近：{suggestions}）" if suggestions else ""
        shown_rows = rows if full else rows[:6]
        lines.append(f"{pn}（第 {'、'.join(str(r) for r in shown_rows)} 行，共 {len(rows)} 行）{suffix}")
    return WorkbookError(
        "part_not_found",
        f"共 {len(merge.unresolved_pns)} 个 PN 未匹配备件主数据，请修正后重传："
        + "；".join(lines if full else lines[:20])
        + ("……" if not full and len(lines) > 20 else ""),
    )


def _v2_merge_row(
    *,
    sheet: str, row_label: str, entity_id, row, index: dict[str, int],
    base_fields: tuple[str, ...], server_values: dict[str, object],
    baseline: dict[str, str], ctx: _V2MergeContext,
) -> tuple | None:
    """三路合并一行：未触碰返回 ``None``，否则返回**已 rebase 的行**。

    - 未触碰（用户值==导出基线）：返回 None，调用方跳过该行（服务端已变
      也不回写——自动 rebase，取代整本 stale 作废）。
    - 触碰且服务端未变：登记变更，走既有应用路径。
    - 触碰且服务端已变且与用户值不同：冲突；force_takeover 时登记接管放行。

    2026-09-03：返回 rebase 后的行，而不是布尔。本函数只做**分类**，不限制
    下游写什么；而下游（``_v2_refill_for_existing_line``、05 的 CollectionOp）
    是拿整行单元格与服务端现值逐一比对来生成 update 的。于是「用户没碰、但
    导出之后被别人改过」的字段，会带着导出时的旧值把别人的改动**静默盖掉且
    不报冲突**——正是 D-02 明令禁止、也是 09-02 事故的那一类。这里把未触碰
    的基线字段换成服务端现值，下游比对自然不再产生 diff。

    调用方两条规则（2026-09-08 起 03/04/05/06 全部遵守）：

    - 规则 A：凡属 ``base_fields`` 的列，**解析必须发生在本函数返回之后**，且调用方
      必须把返回值绑定到名字并回写 ``row``。此前 04/06 把返回值只当布尔用、05 的
      金额在合并前就解析好了，于是「只改一个备注」的上传会把他人改过的金额 / 数量 /
      报销人 / 日期静默改回导出时的旧值，且因未触碰而不报冲突——``merge.guard`` 拿
      server_values 登记，应用期 CAS 照样放行，救不了。
    - 规则 B：用来**定位服务端实体的身份键**（如 05 的报告月份、实体ID）必须在合并
      之前解析，且**绝不能**出现在 ``base_fields`` 里——rebase 会改写身份键，把行悄悄
      漂到另一个月/另一条实体上，那比本 bug 更糟。
    """
    touched = _v2_touched_fields(
        row=row, index=index, base_fields=base_fields, baseline=baseline)
    if not touched:
        return None
    for name, user_value in touched.items():
        server_value = _v2_hash_value(server_values.get(name))
        if user_value == server_value:
            continue
        ctx.record(
            sheet=sheet, row_label=row_label, entity_id=entity_id, field=name,
            old=server_value, new=user_value,
            conflict=server_value != baseline.get(name, ""),
            base=baseline.get(name, ""),
        )
    rebased = list(row)
    for name in base_fields:
        if name in touched:
            continue
        column = index.get(name)
        if column is None or column >= len(rebased):
            continue
        rebased[column] = server_values.get(name)
    return tuple(rebased)


def _v2_touched_fields(
    *, row, index: dict[str, int], base_fields: tuple[str, ...],
    baseline: dict[str, str],
) -> dict[str, str]:
    """用户改过的基线字段（用户值≠导出基线）。空 = 未触碰行。"""
    user_values = {
        name: _v2_hash_value(_cell(row, index, name)) for name in base_fields
    }
    return {
        name: value for name, value in user_values.items()
        if value != baseline.get(name, "")
    }


def _v2_server_row_changed(
    *, server_values: dict[str, object], baseline: dict[str, str],
    fields: tuple[str, ...],
) -> bool:
    return any(
        _v2_hash_value(server_values.get(name)) != baseline.get(name, "")
        for name in fields
    )
