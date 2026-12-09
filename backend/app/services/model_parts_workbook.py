"""ITSP 与 Shop 共用的机型池 v3 导出格式。仅转换一份已授权的目录快照。"""

import io
import re
from collections import defaultdict
from collections.abc import Callable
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


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    modelIds: list[Identity] = Field(min_length=1, max_length=1000)
    partIds: list[Identity] | None = Field(default=None, max_length=50000)
    pendingIds: list[Identity] | None = Field(default=None, max_length=50000)
    memberKeys: list[MemberKey] | None = Field(default=None, max_length=50000)
    includeImages: bool = False
    expectedRevision: int = Field(ge=0)
    plan: dict[Identity, Count] | None = None

    @model_validator(mode="after")
    def validate_scope(self):
        for ids in (self.modelIds, self.partIds, self.pendingIds):
            if ids and len(ids) != len(set(ids)):
                raise ValueError("所选对象重复")
        if self.plan is not None and (
            set(self.plan) != set(self.modelIds)
            or self.partIds is not None
            or self.pendingIds is not None
            or self.memberKeys is not None
        ):
            raise ValueError("计划台数必须覆盖所选机型，测算须使用完整机型池")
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


def _row(ws, *values):
    # 字符串（含数字 PN、前导零、等号开头的原号）必须作为文本写入。
    cells = []
    for value in values:
        if isinstance(value, str):
            cell = WriteOnlyCell(ws, value=ILLEGAL_CHARACTERS_RE.sub("", value))
            cell.data_type = "s"
        else:
            cell = WriteOnlyCell(ws, value=value)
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
        keys = {(k.modelId, k.partId) for k in body.memberKeys}
        if keys.difference((r["modelId"], r["partId"]) for r in members):
            raise ExportScopeChanged("筛选结果中的归属已更新")
        members = [r for r in members if (r["modelId"], r["partId"]) in keys]
    if body.pendingIds is not None:
        selected = set(body.pendingIds)
        if selected.difference(r["id"] for r in pending):
            raise ExportScopeChanged("部分待核记录已变更")
        pending = [r for r in pending if r["id"] in selected]
    return models, members, pending


def make_workbook(
    catalog: dict, body: ExportRequest, stock_as_of, load_images: Callable
) -> bytes:
    models, members, pending = _scope(catalog, body)
    grouped = defaultdict(list)
    for m in members:
        grouped[m["partId"]].append(m)
    parts = {p["id"]: p for p in catalog["parts"] if p["id"] in grouped}
    if sum(len(r["evidence"]) for r in members) + len(pending) > 50000:
        raise ExportTooLarge("本次导出超过 50000 条明细，请分池导出")
    if body.includeImages and len(parts) > 200:
        raise ExportTooLarge("带图导出限 200 个 PN，请缩小范围或取消嵌图")
    book = Workbook()
    book.remove(book.active)
    summary = _sheet(
        book,
        "备件清单",
        [
            ("PN", 24),
            ("品名", 32),
            ("分类", 18),
            ("规格", 38),
            ("适用机型", 34),
            ("好件在手", 14),
            ("坏件在手", 14),
            ("库存读取时间", 34),
            ("缩略图", 18),
        ],
    )
    detail = _sheet(book, "适用明细", _DETAIL)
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
    plan_sheet = None
    if body.plan:
        plan_sheet = _sheet(
            book,
            "缺件清单",
            [
                ("PN", 24),
                ("品名", 30),
                ("机型及计划台数", 38),
                ("需求合计", 16),
                ("好件在手", 16),
                ("坏件在手", 16),
                ("缺件数", 16),
            ],
        )
    per_model = {}
    if len(models) > 1:
        for mid, model in models.items():
            # 数字序号保证同名、非法字符或截断后的名称仍唯一。
            name = re.sub(r"[\\/*?:\[\]\x00-\x1f]", "-", model["name"]).strip("'")
            title = (f"{len(per_model) + 1}-" + name)[:31].rstrip("'")
            per_model[mid] = _sheet(book, title, _DETAIL)
    images = load_images(list(parts)) if body.includeImages and parts else {}
    for row, (pid, part) in enumerate(parts.items(), start=2):
        entries = grouped[pid]
        good, bad = part["good"], part["bad"]
        good_cell = "待查" if good is None else good
        bad_cell = "待查" if bad is None else bad
        preview = images.get(pid)
        _row(
            summary,
            part["pn"],
            part["name"],
            part["category"],
            "、".join(part["specs"]),
            "、".join(models[r["modelId"]]["name"] for r in entries),
            good_cell,
            bad_cell,
            str(stock_as_of) if stock_as_of else "待查",
            None if preview else ("无可用缩略图" if body.includeImages else "未选嵌图"),
        )
        if preview:
            img = Image(io.BytesIO(preview))
            ratio = min(1, 88 / img.width, 60 / img.height)
            img.width, img.height = (
                int(img.width * ratio) or 1,
                int(img.height * ratio) or 1,
            )
            summary.add_image(img, f"I{row}")
            summary.row_dimensions[row].height = 48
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
                )
                _row(detail, *values)
                if model_id in per_model:
                    _row(per_model[model_id], *values)
        if plan_sheet is not None:
            plan = body.plan
            demand = (
                None
                if any(r.get("quantity") is None for r in entries)
                else sum(plan[r["modelId"]] * r["quantity"] for r in entries)
            )
            if demand is not None and demand > 2**53 - 1:
                demand = None
            _row(
                plan_sheet,
                part["pn"],
                part["name"],
                "、".join(
                    f"{models[r['modelId']]['name']} × {plan[r['modelId']]}"
                    for r in entries
                ),
                "待核实" if demand is None else demand,
                good_cell,
                bad_cell,
                "待核实" if demand is None or good is None else max(0, demand - good),
            )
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
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()
