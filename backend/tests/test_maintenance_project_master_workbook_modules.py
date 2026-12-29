"""项目总表模块边界、兼容入口和全量导出行号回归。"""

import ast
import io
import json
from datetime import date
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path
from typing import get_type_hints

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment
from openpyxl.worksheet.worksheet import Worksheet

from app.services import maintenance_master, maintenance_project_master_workbook as master
from app.services.maintenance_master import (
    cost_writes,
    formatting,
    legacy_apply,
    merge,
    plans,
    site_rows,
    validation,
    write_contracts,
    write_demands,
    write_finance,
    write_site,
)
from tests.boss_board_helpers import assign, import_wbdd, make_project


def test_wrapping_preserves_other_properties_and_shared_style():
    sheet = Workbook().active
    sheet["A1"].alignment = sheet["B1"].alignment = Alignment(horizontal="right", indent=1)
    formatting.wrap_cell(sheet["A1"])
    result = sheet["A1"].alignment
    assert result.vertical == "top" and result.wrap_text
    assert result.horizontal == "right" and result.indent == 1
    assert not sheet["B1"].alignment.wrap_text and sheet["B1"].alignment.vertical is None


def test_extracted_row_types_resolve_to_shared_models():
    assert get_type_hints(cost_writes._merge_manual_cost_to_line)["refill"] is plans.CostRefill
    assert get_type_hints(site_rows._v2_note_voided_site_row)["merge"] is merge._V2MergeContext


def test_master_compatibility_entry_uses_one_plan_and_the_same_write_stages():
    assert master.MasterV2Plan is plans.MasterV2Plan
    assert master.validate is legacy_apply.validate
    assert master.validate_project_master_v2 is validation.validate_project_master_v2
    assert master._ensure_contract_for_xsdd_apply is write_contracts._ensure_contract_for_xsdd_apply
    assert master._apply_v2_demand_costs is write_demands._apply_v2_demand_costs
    assert master._apply_v2_site_issues is write_site._apply_v2_site_issues
    assert master._apply_v2_expenses_and_receipts is write_finance._apply_v2_expenses_and_receipts
    assert master._apply_v2_milestones is write_finance._apply_v2_milestones


def test_master_internal_imports_form_a_dag_without_facade_back_references():
    package = Path(maintenance_master.__file__).parent
    graph = TopologicalSorter()
    for path in package.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            parent = node.module if isinstance(node, ast.ImportFrom) else ""
            if isinstance(node, ast.ImportFrom) and node.level:
                parent = resolve_name("." * node.level + (parent or ""), maintenance_master.__name__)
            for alias in node.names:
                assert alias.name != "*", path
                name = f"{parent}.{alias.name}" if parent else alias.name
                assert master.__name__ not in name, path
                if name.startswith(maintenance_master.__name__ + "."):
                    child = name.removeprefix(maintenance_master.__name__ + ".").split(".")[0]
                    graph.add(path.stem, child)
    graph.prepare()


def test_global_export_keeps_hidden_keys_and_tokens_without_per_row_scans(
    db, tmp_path, monkeypatch,
):
    project = make_project(db)
    for order in import_wbdd(db, tmp_path, orders=2, lines_per_order=4):
        assign(db, order, project)
    original = Worksheet.max_row
    scans = []

    def count_scans(ws):
        if ws.title == master.GLOBAL_SHEET:
            scans.append(ws.title)
        return original.fget(ws)

    def export(counter):
        scans.clear()
        with monkeypatch.context() as patch:
            patch.setattr(master.get_settings(), "maintenance_workbook_row_counter", counter)
            patch.setattr(Worksheet, "max_row", property(count_scans))
            content = master.build_global_lines(
                db, preset="custom", date_from=date(2026, 1, 1), date_to=date(2026, 12, 31),
                allowed_project_ids={project.project_id},
            )
        sheet = load_workbook(io.BytesIO(content))[master.GLOBAL_SHEET]
        assert sheet.column_dimensions["M"].hidden and sheet.column_dimensions["N"].hidden
        return list(sheet.values)

    rows = export(True)
    assert len(rows) == 9
    assert len(scans) <= 1
    assert len({row[12] for row in rows[1:]}) == 8
    for row in rows[1:]:
        assert json.loads(row[13])["payload"]["line_id"] == row[12]
    assert export(False) == rows
    assert len(scans) >= 8
