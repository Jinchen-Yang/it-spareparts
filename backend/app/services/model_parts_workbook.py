"""ITSP 与 Shop 共用的机型池 v3 导出格式。仅转换一份已授权的目录快照。"""

import io
import re
from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, WriteOnlyCell
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field, model_validator

Identity = Annotated[str, Field(min_length=1, max_length=256)]
Count = Annotated[int, Field(ge=1, le=1_000_000)]


class MemberKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    modelId: Identity
    partId: Identity


class GroupedMemberKey(MemberKey):
    membershipVersion: str = Field(pattern=r"^[0-9a-f]{64}$")
    groupName: str | None = Field(min_length=1, max_length=64)
    # 分类快照可以是空字符串。按原值核对，写入工作簿时再补展示名称。
    majorCategory: str = Field(max_length=256)
    category: str = Field(max_length=256)


class CompositionLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    partId: Identity
    position: str = Field(min_length=1, max_length=512)
    condition: str = Field(max_length=512)
    quantity: Count
    unitPriceCents: int | None = Field(ge=0, le=9_999_999_999)


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    modelIds: list[Identity] = Field(min_length=1, max_length=1000)
    partIds: list[Identity] | None = Field(default=None, max_length=50000)
    pendingIds: list[Identity] | None = Field(default=None, max_length=50000)
    memberKeys: list[MemberKey | GroupedMemberKey] | None = Field(default=None, max_length=50000)
    includeImages: bool = False
    expectedRevision: int = Field(ge=0)
    composition: list[CompositionLine] | None = Field(
        default=None, min_length=1, max_length=50000
    )

    @model_validator(mode="after")
    def validate_scope(self):
        for ids in (self.modelIds, self.partIds, self.pendingIds):
            if ids and len(ids) != len(set(ids)):
                raise ValueError("所选对象重复")
        if self.memberKeys:
            if len({(k.modelId, k.partId) for k in self.memberKeys}) != len(self.memberKeys):
                raise ValueError("所选归属重复")
            if len({type(k) for k in self.memberKeys}) > 1:
                raise ValueError("分组核对字段不完整，请刷新清单")
            if (
                isinstance(self.memberKeys[0], GroupedMemberKey)
                and self.partIds is not None
                and {k.partId for k in self.memberKeys} != set(self.partIds)
            ):
                raise ValueError("所选 PN 和分组归属不一致，请刷新清单")
        if self.composition is not None:
            if len(self.modelIds) != 1 or any(
                items is not None
                for items in (self.partIds, self.pendingIds, self.memberKeys)
            ):
                raise ValueError("配置估价须单选机型，并仅提交本次选装的部件")
            positions = {line.position for line in self.composition}
            if len(positions) != len(self.composition) or any(
                not p.strip() for p in positions
            ):
                raise ValueError("每个选装部位只能选择一个 PN，部位不能为空")
        return self


class ExportScopeChanged(ValueError):
    pass


class ExportTooLarge(ValueError):
    pass


MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOWNLOAD_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Disposition": 'attachment; filename="model-parts.xlsx"',
}


def _sheet(book, name, columns):
    ws = book.create_sheet(name)
    ws.append([label for label, _ in columns])
    for cell, (_, width) in zip(ws[1], columns, strict=True):
        cell.fill = PatternFill("solid", fgColor="214458")
        cell.font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[cell.column_letter].width = width
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "B2"
    return ws


def _excel_text(value: str) -> str:
    # 历史主档文本可能含 XML 1.0 禁用字符，仅在生成文件时移除。
    return ILLEGAL_CHARACTERS_RE.sub("", value).replace("\ufffe", "").replace("\uffff", "")


def _row(ws, *values):
    # 字符串（含数字 PN、前导零、等号开头的原号）必须作为文本写入。
    cells = []
    for value in values:
        if isinstance(value, str):
            cell = WriteOnlyCell(ws, value=_excel_text(value))
            cell.data_type = "s"
        else:
            cell = WriteOnlyCell(ws, value=value)
        if isinstance(value, Decimal):
            cell.number_format = "#,##0.00"
        cell.alignment = _WRAP
        cells.append(cell)
    ws.append(cells)


_WRAP = Alignment(vertical="center", wrap_text=True)
_DETAIL = [
    ("机型", 26),
    ("PN", 24),
    ("品名", 30),
    ("原文编号", 32),
    ("部位", 20),
    ("适用配置", 32),
    ("来源", 42),
    ("依据状态", 16),
    ("单台用量", 14),
    ("备注", 34),
]


def _scope(catalog, body):
    if catalog["revision"] != body.expectedRevision:
        raise ExportScopeChanged("目录已有更新，请刷新后重新选择导出范围")
    ids = set(body.modelIds)
    models = {m["id"]: m for m in catalog["models"] if m["id"] in ids}
    members = [r for r in catalog["members"] if r["modelId"] in ids]
    pending = [r for r in catalog["pending"] if r["modelId"] in ids]
    if len(models) != len(ids):
        raise ExportScopeChanged("有机型已移出目录，请刷新后再试")
    if body.partIds is not None:
        selected = set(body.partIds)
        if selected.difference(r["partId"] for r in members):
            raise ExportScopeChanged("部分勾选的备件已移出所选机型")
        members = [r for r in members if r["partId"] in selected]
    if body.memberKeys is not None:
        keys = {(k.modelId, k.partId): k for k in body.memberKeys}
        members = [r for r in members if (r["modelId"], r["partId"]) in keys]
        if len(members) != len(keys):
            raise ExportScopeChanged("筛选结果中的归属已更新")
        # 主档合并、撤销和分类调整不递增机型目录版本。逐项核对员工看到的归属。
        parts = {part["id"]: part for part in catalog["parts"]}
        for row in members:
            key = keys[row["modelId"], row["partId"]]
            if not isinstance(key, GroupedMemberKey):
                continue
            part = parts[row["partId"]]
            if (
                row.get("membershipVersion") != key.membershipVersion
                or "groupName" not in row
                or row["groupName"] != key.groupName
                or part.get("majorCategory") != key.majorCategory
                or part["category"] != key.category
            ):
                raise ExportScopeChanged("备件归属或分组已更新，请刷新后重新选择导出范围")
    if body.pendingIds is not None:
        selected = set(body.pendingIds)
        if selected.difference(r["id"] for r in pending):
            raise ExportScopeChanged("部分待核记录已变更")
        pending = [r for r in pending if r["id"] in selected]
    return models, members, pending


def _load_images(ids, body, load_images):
    if not body.includeImages or not ids:
        return {}
    if len(ids) > 200:
        raise ExportTooLarge("带图导出限 200 个 PN，请缩小范围或取消嵌图")
    return load_images(list(ids))


def _thumbnail(ws, row, col, preview, requested):
    if not preview:
        ws.cell(row, col).value = "无可用缩略图" if requested else "未选嵌图"
        return
    img = Image(io.BytesIO(preview))
    ratio = min(1, 88 / img.width, 60 / img.height)
    img.width, img.height = (
        max(1, int(img.width * ratio)),
        max(1, int(img.height * ratio)),
    )
    ws.add_image(img, ws.cell(row, col).coordinate)
    ws.row_dimensions[row].height = 48


def _yuan(cents):
    # Excel 仅保留 15 位有效数字。大额小计、合计按精确到分的文本输出。
    value = Decimal(cents).scaleb(-2)
    return value if cents < 10**15 else format(value, ".2f")


def _composition(book, model, parts, members, lines, body, load_images):
    selected = {(line.partId, line.position, line.condition) for line in lines}
    sources = defaultdict(dict)
    for member in members:
        for row in member["evidence"]:
            key = (member["partId"], row["position"], row["condition"])
            if row["status"] == "confirmed" and key in selected:
                sources[key][row["source"]] = None
    ids = {line.partId for line in lines}
    if selected.difference(sources) or ids.difference(parts):
        raise ExportScopeChanged(
            "所选 PN、部位和适用配置缺少同一条已确认依据，请刷新后重新选择"
        )
    images = _load_images(ids, body, load_images)
    ws = _sheet(
        book,
        "整机配置",
        [
            ("机型", 26),
            ("部位", 20),
            ("适用配置", 30),
            ("PN", 24),
            ("品名", 32),
            ("实装数量", 14),
            ("参考单价（元）", 20),
            ("小计（元）", 30),
            ("来源", 40),
            ("缩略图", 18),
        ],
    )
    known_cents = 0
    missing_prices = 0
    first_picture_row = {}
    for row, line in enumerate(lines, start=2):
        part = parts[line.partId]
        unit = line.unitPriceCents
        amount = None if unit is None else unit * line.quantity
        if amount is None:
            missing_prices += 1
        else:
            known_cents += amount
        key = (line.partId, line.position, line.condition)
        _row(
            ws,
            model["name"],
            line.position,
            line.condition,
            part["pn"],
            part["name"],
            line.quantity,
            "待询价" if unit is None else _yuan(unit),
            "待核实" if amount is None else _yuan(amount),
            "、".join(filter(None, sources[key])),
        )
        if line.partId in first_picture_row:
            ws.cell(row, 10).value = f"见第 {first_picture_row[line.partId]} 行"
        else:
            preview = images.get(line.partId)
            _thumbnail(ws, row, 10, preview, body.includeImages)
            if preview:
                first_picture_row[line.partId] = row
    ws.auto_filter.ref = f"A1:J{ws.max_row}"
    _row(ws, None, None, None, None, None, None, "已知小计（元）", _yuan(known_cents))
    _row(
        ws,
        None,
        None,
        None,
        None,
        None,
        None,
        "所选配置参考价（元）",
        f"待核实（{missing_prices} 项待询价）"
        if missing_prices
        else _yuan(known_cents),
    )


def make_workbook(catalog: dict, body: ExportRequest, load_images: Callable) -> bytes:
    models, members, pending = _scope(catalog, body)
    book = Workbook()
    book.remove(book.active)
    if body.composition is not None:
        _composition(
            book,
            models[body.modelIds[0]],
            {p["id"]: p for p in catalog["parts"]},
            members,
            body.composition,
            body,
            load_images,
        )
    else:
        _catalog_sheets(book, catalog, models, members, pending, body, load_images)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def _summary_group(entries, per_model):
    if len(entries) == 1:
        return entries[0].get("groupName")
    # 同一 PN 的组名只在所属机型内有效。使用分表名区分同名机型。
    return "\n".join(
        f"{per_model[entry['modelId']].title} · {entry['groupName']}"
        for entry in entries
        if entry.get("groupName")
    ) or None


def _catalog_sheets(book, catalog, models, members, pending, body, load_images):
    grouped = defaultdict(list)
    for m in members:
        grouped[m["partId"]].append(m)
    parts = {p["id"]: p for p in catalog["parts"] if p["id"] in grouped}
    if sum(len(r["evidence"]) for r in members) + len(pending) > 50000:
        raise ExportTooLarge("本次导出超过 50000 条明细，请分池导出")
    # 保留旧版列序和缩略图锚点，未升级的 v3 快照仍导出原格式。
    grouped_catalog = any("majorCategory" in p for p in parts.values()) or any(
        "groupName" in member for member in members
    )
    extra_columns = [("大类", 18), ("自定义组", 36)] if grouped_catalog else []
    summary = _sheet(
        book,
        "备件清单",
        [
            ("PN", 24),
            ("品名", 32),
            ("分类", 18),
            ("规格", 38),
            ("适用机型", 34),
            ("缩略图", 18),
            *extra_columns,
        ],
    )
    detail = _sheet(book, "适用明细", _DETAIL + extra_columns)
    review = _sheet(
        book,
        "待核对",
        [
            ("机型", 26),
            ("原文编号", 24),
            ("部位", 20),
            ("适用配置", 30),
            ("来源", 40),
            ("待核原因", 18),
            ("候选备件编号", 28),
        ],
    )
    per_model = {}
    if len(models) > 1:
        for mid, model in models.items():
            # 数字序号保证同名、非法字符或截断后的名称仍唯一。
            name = re.sub(r"[\\/*?:\[\]\x00-\x1f]", "-", _excel_text(model["name"])).strip("'")
            title = (f"{len(per_model) + 1}-" + name)[:31].rstrip("'")
            per_model[mid] = _sheet(book, title, _DETAIL + extra_columns)
    images = _load_images(parts, body, load_images)
    for row, (pid, part) in enumerate(parts.items(), start=2):
        entries = grouped[pid]
        major = (part.get("majorCategory") or "").strip() or part["category"].strip() or "未分类"
        extra = (None, major, _summary_group(entries, per_model)) if grouped_catalog else ()
        _row(
            summary,
            part["pn"],
            part["name"],
            part["category"],
            "、".join(part["specs"]),
            "、".join(models[r["modelId"]]["name"] for r in entries),
            *extra,
        )
        _thumbnail(summary, row, 6, images.get(pid), body.includeImages)
        for entry in entries:
            model_id = entry["modelId"]
            qty = entry.get("quantity")
            for evidence in entry["evidence"]:
                values = (
                    models[model_id]["name"],
                    part["pn"],
                    part["name"],
                    "、".join(evidence["rawPns"]),
                    evidence["position"],
                    evidence["condition"],
                    evidence["source"],
                    "已确认" if evidence["status"] == "confirmed" else "待核对",
                    "待核实" if qty is None else qty,
                    entry.get("note", ""),
                    *((major, entry.get("groupName")) if grouped_catalog else ()),
                )
                _row(detail, *values)
                if model_id in per_model:
                    _row(per_model[model_id], *values)
    for r in pending:
        _row(
            review,
            models[r["modelId"]]["name"],
            r["rawPn"],
            r["position"],
            r["condition"],
            r["source"],
            "无匹配" if r["reason"] == "unknown" else "需确认",
            "、".join(r["candidateIds"]),
        )
    for ws in book:
        ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"
