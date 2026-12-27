"""氚云三单（RKD/返库/BXD）导入与返库出账测试（C1b）。"""

import io
import zipfile
from datetime import date
from xml.sax.saxutils import escape

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceOrder
from app.models.maintenance_doc_import import (
    MaintenanceDocHeadRow,
    MaintenanceDocImportBatch,
    MaintenanceDocLineRow,
    MaintenanceRkdReturnLine,
)
from app.models.maintenance_front_stock import MaintenanceFrontStock
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectContract
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.models.system import SysImportBatch
from app.services import maintenance_doc_import as docs
from app.services import maintenance_front_stock as front_stock


def _doc_workbook(*, sheet_title: str, head_headers: list[str], line_headers: list[str],
                  rows: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.append(["F0000001", "F0000032"])  # 字段码行
    ws.append(head_headers + line_headers)
    for row in rows:
        ws.append(row["head"])
        for line in row["lines"]:
            ws.append([""] * len(head_headers) + line)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


_RETURN_HEAD = [
    "返库类别", "返库类型", "返库备件/整机", "返库日期", "客户名称", "项目名称",
    "维保销售订单", "维保需求单(备件)", "维保需求单", "仓储中心", "数据状态", "备注",
    "返库单号", "数据ID(不可修改)",
]
_RETURN_LINE = [
    "备件明细.备件自贴码", "备件明细.备件PN", "备件明细.备件SN号", "备件明细.备件测试结果",
    "备件明细.入库库位", "备件明细.产品描述", "备件明细.返库数量", "备件明细.数据ID(不可修改)",
    "备件明细.序号", "备件明细.入库仓库",
]

_RKD_HEAD = [
    "入库单号", "入库日期", "入库类别", "入库备件/整机", "数据状态", "仓储中心",
    "项目名称", "维保需求单", "采购订单", "供应商", "退货类型", "退返入库通知单", "备注",
]
_RKD_LINE = [
    "备件明细.备件PN", "备件明细.备件自贴码", "备件明细.备件SN", "备件明细.测试结果",
    "备件明细.入库库位", "备件明细.备件描述", "备件明细.入库数量", "备件明细.销售单价",
    "备件明细.销售金额", "备件明细.采购单价", "备件明细.金额", "备件明细.数据ID(不可修改)",
    "备件明细.序号",
]

_BXD_HEAD = [
    "费用单号", "报销人员", "报销类别", "支出事由", "维保销售订单", "销售订单",
    "客户名称", "销售人员", "报销金额", "实付金额", "付款方式", "报销日期", "备注",
    "数据状态", "数据ID(不可修改)", "流程状态",
]
_BXD_LINE = [
    "报销明细.费用分类", "报销明细.单据数量", "报销明细.报销金额", "报销明细.备注",
    "报销明细.数据ID(不可修改)", "报销明细.序号",
]


@pytest.fixture()
def front_stock_seed(db):
    project = MaintenanceProject(
        project_id="doc-project-1",
        project_code="DOC测试项目",
        display_name="DOC测试项目",
        lifecycle_status="ongoing",
        is_active=True,
    )
    db.add(project)
    db.flush()
    import_batch = SysImportBatch(
        filename="w.xlsx", file_type="maintenance", file_hash="h2", status="success"
    )
    db.add(import_batch)
    db.flush()
    order = FMaintenanceOrder(
        raw_order_id="doc-wbd-raw-1",
        order_no="WBDD-20260702-0014",
        order_date=date(2026, 7, 2),
        demand_type="补库供货",
        business_type="整体维保",
        project_raw="DOC测试项目",
        project_std="DOC测试项目",
        warehouse="北京成品仓",
        data_status="已生效",
        linked_sales_order_no="XSDD-20250731-0035",
        import_batch_id=import_batch.id,
    )
    db.add(order)
    db.flush()
    db.add(
        MaintenanceSourceOrderAssignment(
            assignment_id="doc-assign-1",
            source_order_id="doc-wbd-raw-1",
            project_id="doc-project-1",
            is_active=True,
            created_by="合成归属人",
        )
    )
    part = DimPart(pn_std="02311AYV", description="8G 内存")
    db.add(part)
    db.commit()
    return {"project_id": project.project_id, "part_id": part.id}


def _seed_front_stock(db, *, part_id, qty):
    front_stock.apply_movement(
        db,
        project_id="doc-project-1",
        part_id=part_id,
        kind="shipment_in",
        source_type="f_maintenance_line",
        source_ref=f"seed-{qty}",
        qty=qty,
        warehouse_name="DOC测试项目",
        operated_by="合成测试员",
    )
    db.commit()


def _seed_xsdd_contract_project(db, *, contract_no, intervals):
    project = MaintenanceProject(
        project_id="doc-xsdd-only-project", project_code="DOC-XSDD-ONLY",
        display_name="仅销售单号归属项目", lifecycle_status="ongoing", is_active=True,
    )
    db.add(project)
    db.flush()
    for index, (effective_from, effective_to) in enumerate(intervals):
        db.add(MaintenanceProjectContract(
            project_contract_id=f"doc-xsdd-contract-{index}", project_id=project.project_id,
            contract_id="doc-xsdd-stable-raw-id", contract_no=contract_no,
            status_mapping_state="mapped", status_mapping_version="doc-test-v1",
            included_in_total=True, effective_from=effective_from, effective_to=effective_to,
            source="doc-test", version=1,
        ))
    db.flush()
    return project


def test_resolve_xsdd_only_document_with_adjacent_contract_history(db):
    number = "XSDD-20250101-0001"
    project = _seed_xsdd_contract_project(
        db, contract_no=number,
        intervals=[
            (date(2025, 1, 1), date(2025, 7, 1)),
            (date(2025, 7, 1), date(2026, 1, 1)),
        ],
    )
    # Both legal, adjacent versions identify one project. A document has no
    # WBDD or project-name hint and must not treat two rows as two owners.
    head = MaintenanceDocHeadRow(xsdd_no=number)
    assert head.wbdd_no is None and head.project_name is None
    assert db.scalar(select(func.count()).select_from(FMaintenanceOrder)) == 0
    assert db.scalar(select(func.count()).select_from(MaintenanceProjectContract)) == 2
    assert docs._resolve_project_id(db, head) == project.project_id


def test_resolve_xsdd_only_document_when_contract_stores_bare_number(db):
    number = "20250101-0002"
    project = _seed_xsdd_contract_project(
        db, contract_no=number, intervals=[(date(2025, 1, 1), None)],
    )
    # Parsed documents retain XSDD-, while a legal historical contract may
    # store the bare identity. The spelling difference cannot lose its owner.
    head = MaintenanceDocHeadRow(xsdd_no=f"XSDD-{number}")
    assert head.wbdd_no is None and head.project_name is None
    assert db.scalar(select(func.count()).select_from(FMaintenanceOrder)) == 0
    assert docs._resolve_project_id(db, head) == project.project_id


def test_parse_return_order(db, front_stock_seed):
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RETURN_HEAD,
        line_headers=_RETURN_LINE,
        rows=[{
            "head": ["维保返件", "其他退回", "备件", "2026-08-03", "新华三集团",
                     "DOC测试项目", "XSDD-20260203-0029", "WBDD-20260203-0026", "",
                     "广州仓", "已生效", "项目不用了", "RKN-001", "HEAD-1"],
            "lines": [
                ["BBF67977341", "02311AYV", "S0M59S5M", "成品", "GZCP-01", "HP HDD", "1", "LID-1", "1", "广州仓"],
                ["BBF67977342", "02311AYV", "S0M59S5N", "成品", "GZCP-01", "HP HDD", "2", "LID-2", "2", "广州仓"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    assert len(parsed["heads"]) == 1
    assert parsed["line_count"] == 2
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    heads = db.execute(
        select(MaintenanceDocHeadRow).where(MaintenanceDocHeadRow.batch_id == batch_id)
    ).scalars().all()
    assert heads[0].head_no == "RKN-001"
    assert heads[0].wbdd_no == "WBDD-20260203-0026"
    assert heads[0].xsdd_no == "XSDD-20260203-0029"
    lines = db.execute(
        select(MaintenanceDocLineRow).where(MaintenanceDocLineRow.batch_id == batch_id)
    ).scalars().all()
    assert len(lines) == 2
    assert lines[0].pn == "02311AYV"
    assert float(lines[0].qty) == 1.0
    assert lines[0].test_result == "成品"


def test_apply_return_order_reduces_front_stock(db, front_stock_seed):
    _seed_front_stock(db, part_id=front_stock_seed["part_id"], qty=5)
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RETURN_HEAD,
        line_headers=_RETURN_LINE,
        rows=[{
            "head": ["维保返件", "其他退回", "备件", "2026-08-03", "新华三集团",
                     "DOC测试项目", "XSDD-20260203-0029", "WBDD-20260702-0014", "",
                     "广州仓", "已生效", "", "RKN-001", "HEAD-1"],
            "lines": [
                ["", "02311AYV", "", "成品", "", "", "2", "LID-1", "1", ""],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["applied_lines"] == 1
    assert summary["canonical_effect"] == "front_stock_return_out"
    stock = db.execute(
        select(MaintenanceFrontStock).where(
            MaintenanceFrontStock.project_id == "doc-project-1"
        )
    ).scalar_one()
    assert float(stock.qty) == 3.0


def test_apply_return_order_bad_part_not_deducted(db, front_stock_seed):
    # 坏品是消耗返还（F3 分子），不扣前置库；批次仍可 applied（非异常）
    _seed_front_stock(db, part_id=front_stock_seed["part_id"], qty=1)
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RETURN_HEAD,
        line_headers=_RETURN_LINE,
        rows=[{
            "head": ["维保返件", "其他退回", "备件", "2026-08-03", "新华三集团",
                     "DOC测试项目", "", "WBDD-20260702-0014", "",
                     "广州仓", "已生效", "", "RKN-002", "HEAD-2"],
            "lines": [
                ["", "02311AYV", "", "坏品", "", "", "5", "LID-1", "1", ""],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["applied_lines"] == 0
    stock = db.execute(
        select(MaintenanceFrontStock).where(
            MaintenanceFrontStock.project_id == "doc-project-1"
        )
    ).scalar_one()
    assert float(stock.qty) == 1.0
    batch = db.get(MaintenanceDocImportBatch, batch_id)
    assert batch.status == "applied"


def test_apply_return_order_negative_balance_fail_closed(db, front_stock_seed):
    # 已消耗件不在账本：出账超结存 → 应用失败关闭，整批零写入
    _seed_front_stock(db, part_id=front_stock_seed["part_id"], qty=1)
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RETURN_HEAD,
        line_headers=_RETURN_LINE,
        rows=[{
            "head": ["维保返件", "其他退回", "备件", "2026-08-03", "新华三集团",
                     "DOC测试项目", "", "WBDD-20260702-0014", "",
                     "广州仓", "已生效", "", "RKN-003", "HEAD-3"],
            "lines": [
                ["", "02311AYV", "", "成品", "", "", "5", "LID-1", "1", ""],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0002")
    with pytest.raises(docs.DocBatchError):
        docs.apply_batch(db, batch_id, "合成管理员")
    batch = db.get(MaintenanceDocImportBatch, batch_id)
    assert batch.status == "failed"
    stock = db.execute(
        select(MaintenanceFrontStock).where(
            MaintenanceFrontStock.project_id == "doc-project-1"
        )
    ).scalar_one()
    assert float(stock.qty) == 1.0


def test_parse_rkd_inbound(db, front_stock_seed):
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0010", "2026-08-06", "其他入库", "备件", "已生效",
                     "北京仓", "DOC测试项目", "WBDD-20260702-0014", "", "供应商A", "",
                     "否", ""],
            "lines": [
                ["02311AYV", "S480NA0N920414", "S480NA0N920414", "成品", "BJCP-LS001",
                 "Intel SSD", "2", "800", "1600", "500", "1000", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    assert parsed["line_count"] == 1
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    head = db.execute(
        select(MaintenanceDocHeadRow).where(MaintenanceDocHeadRow.batch_id == batch_id)
    ).scalar_one()
    assert head.head_no == "RKD-20260806-0010"
    line = db.execute(
        select(MaintenanceDocLineRow).where(MaintenanceDocLineRow.batch_id == batch_id)
    ).scalar_one()
    assert line.pn == "02311AYV"
    assert float(line.qty) == 2.0
    assert float(line.amount) == 1000.0


def test_apply_rkd_bad_part_creates_return_fact(db, front_stock_seed):
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0010", "2026-08-06", "维保拆旧返件", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["02311AYV", "", "", "坏品", "", "", "1", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["canonical_effect"] == "rkd_return_facts"
    assert summary["applied_lines"] == 1
    batch = db.get(MaintenanceDocImportBatch, batch_id)
    assert batch.status == "applied"
    facts = db.execute(
        select(MaintenanceRkdReturnLine).where(
            MaintenanceRkdReturnLine.batch_id == batch_id
        )
    ).scalars().all()
    assert len(facts) == 1
    fact = facts[0]
    assert fact.project_id == "doc-project-1"
    assert fact.head_no == "RKD-20260806-0010"
    assert fact.pn == "02311AYV"
    assert fact.part_id == front_stock_seed["part_id"]
    assert float(fact.qty) == 1.0
    assert fact.test_result == "坏品"
    assert fact.occurred_at is not None


def test_apply_rkd_good_part_is_not_a_return_fact(db, front_stock_seed):
    # 成品/好件入库不是坏件返还事实，也不进前置库账本（RKD 只记坏件返还）
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0011", "2026-08-06", "其他入库", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["02311AYV", "", "", "成品", "", "", "2", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["canonical_effect"] == "rkd_return_facts"
    assert summary["applied_lines"] == 0
    assert db.scalar(select(func.count()).select_from(MaintenanceRkdReturnLine)) == 0


def test_apply_rkd_missing_pn_fail_closed(db, front_stock_seed):
    # 坏件明细缺 PN 是身份异常：整批失败关闭，不静默生成占位事实（round-5 Blocker 3）
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0012", "2026-08-06", "维保拆旧返件", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["", "", "", "故障", "", "", "3", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    with pytest.raises(docs.DocBatchError):
        docs.apply_batch(db, batch_id, "合成管理员")
    assert db.get(MaintenanceDocImportBatch, batch_id).status == "failed"
    assert db.scalar(select(func.count()).select_from(MaintenanceRkdReturnLine)) == 0


def test_apply_rkd_non_return_category_not_counted(db, front_stock_seed):
    # 采购入库/其他入库/销售退货的坏品不进入返还分子（round-5 Blocker 3）
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0015", "2026-08-06", "采购入库", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["02311AYV", "", "", "坏品", "", "", "5", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["applied_lines"] == 0
    assert db.scalar(select(func.count()).select_from(MaintenanceRkdReturnLine)) == 0


def test_apply_rkd_missing_date_fail_closed(db, front_stock_seed):
    # 返还类主表缺入库日期：失败关闭（round-5 Blocker 3）
    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0016", "", "维保拆旧返件", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["02311AYV", "", "", "废品", "", "", "1", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", data, "入库单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    with pytest.raises(docs.DocBatchError):
        docs.apply_batch(db, batch_id, "合成管理员")
    assert db.get(MaintenanceDocImportBatch, batch_id).status == "failed"


def test_apply_rkd_duplicate_source_conflict_fail_closed(db, front_stock_seed):
    workbook = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RKD_HEAD,
        line_headers=_RKD_LINE,
        rows=[{
            "head": ["RKD-20260806-0013", "2026-08-06", "维保拆旧返件", "备件", "已生效",
                     "北京仓", "", "WBDD-20260702-0014", "", "", "", "否", ""],
            "lines": [
                ["02311AYV", "", "", "坏品", "", "", "1", "", "", "", "", "RKD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("rkd_inbound", workbook, "入库单.xlsx")
    first = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    docs.apply_batch(db, first, "合成管理员")
    # 同一文件换 Idempotency-Key 重传：明细键与已入账事实冲突 → 整批失败关闭
    second = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0002")
    with pytest.raises(docs.DocBatchError):
        docs.apply_batch(db, second, "合成管理员")
    assert db.get(MaintenanceDocImportBatch, second).status == "failed"
    assert db.scalar(select(func.count()).select_from(MaintenanceRkdReturnLine)) == 1


def test_parse_bxd_expense(db, front_stock_seed):
    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{
            "head": ["BXD-20260721-0019", "罗汇康", "维保费用", "北京2026年6月外援费用",
                     "XSDD-20260203-0029", "XSDD-20260203-0029", "新华三集团", "李呈辉",
                     "800", "800", "现金", "2026-07-27", "", "已结束", "BXD-HEAD-1", "已结束"],
            "lines": [
                ["外援费用", "1", "800", "大疆西安机房第二季度巡检", "BXD-LID-1", "1"],
            ],
        }],
    )
    parsed = docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")
    assert parsed["line_count"] == 1
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    head = db.execute(
        select(MaintenanceDocHeadRow).where(MaintenanceDocHeadRow.batch_id == batch_id)
    ).scalar_one()
    assert head.head_no == "BXD-20260721-0019"
    assert head.xsdd_no == "XSDD-20260203-0029"
    line = db.execute(
        select(MaintenanceDocLineRow).where(MaintenanceDocLineRow.batch_id == batch_id)
    ).scalar_one()
    assert float(line.amount) == 800.0


def test_parse_rejects_duplicate_alias_columns():
    """同义重复列必须零写拒绝，不能静默取首列。"""
    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD + ["备注"],
        line_headers=_BXD_LINE,
        rows=[{"head": [
            "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
            "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
            "800", "800", "现金", "2026-07-27", "", "已结束", "BXD-HEAD-1", "已结束",
        ], "lines": []}],
    )
    with pytest.raises(docs.DocParseError, match="重复映射"):
        docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")


def test_parse_rejects_plain_text_over_4096_instead_of_dropping_it():
    """普通文本超长不能悄悄变 None；受控图片/附件仍按 bytes 政策跳过。"""
    head = [
        "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
        "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
        "800", "800", "现金", "2026-07-27", "x" * 4097, "已结束", "BXD-HEAD-1", "已结束",
    ]
    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{"head": head, "lines": []}],
    )
    with pytest.raises(docs.DocParseError, match=r"第 3 行「备注」.*4096"):
        docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")


def _append_continuation_row(data: bytes, *, head_names: list[str],
                             line_names: list[str], head_values: dict,
                             line_values: dict) -> bytes:
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    row: list = [None] * (len(head_names) + len(line_names))
    for name, value in head_values.items():
        row[head_names.index(name)] = value
    for name, value in line_values.items():
        row[len(head_names) + line_names.index(name)] = value
    ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_parse_rejects_oversized_mapped_text_on_continuation_row():
    """明细续行没有主表单据号，但映射列上的超长文本仍必须明确拒绝。"""
    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{"head": [
            "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
            "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
            "800", "800", "现金", "2026-07-27", "", "已结束", "BXD-HEAD-1", "已结束",
        ], "lines": [["交通", "1", "800", "", "BXD-LID-1", "1"]]}],
    )
    data = _append_continuation_row(
        data, head_names=_BXD_HEAD, line_names=_BXD_LINE,
        head_values={"备注": "x" * 4097},
        line_values={"报销明细.报销金额": "10"},
    )
    with pytest.raises(docs.DocParseError, match=r"第 5 行「备注」.*4096"):
        docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")


def test_parse_doc_streaming_rejects_oversized_mapped_text(monkeypatch):
    """大文件流式路径不能把超长映射文本丢成 None。"""
    from app.services import import_safety

    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{"head": [
            "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
            "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
            "800", "800", "现金", "2026-07-27", "x" * 4097, "已结束",
            "BXD-HEAD-1", "已结束",
        ], "lines": []}],
    )
    monkeypatch.setattr(import_safety, "STREAM_THRESHOLD_BYTES", 10)
    with pytest.raises(docs.DocParseError, match=r"第 3 行「备注」.*4096"):
        docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")


def test_parse_doc_streaming_rejects_row_whose_only_value_is_oversize(monkeypatch):
    """整行只有超长信号一个非空值：不能按空行跳过，必须进入映射列校验。"""
    from app.services import import_safety

    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{"head": [
            "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
            "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
            "800", "800", "现金", "2026-07-27", "", "已结束",
            "BXD-HEAD-1", "已结束",
        ], "lines": []}],
    )
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    row: list = [None] * (len(_BXD_HEAD) + len(_BXD_LINE))
    row[_BXD_HEAD.index("备注")] = "x" * 4097
    ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    monkeypatch.setattr(import_safety, "STREAM_THRESHOLD_BYTES", 10)
    with pytest.raises(docs.DocParseError, match=r"第 4 行「备注」.*4096"):
        docs.parse_doc_workbook("bxd_expense", buffer.getvalue(), "费用报销支付单.xlsx")


def test_parse_doc_streaming_ignores_oversized_unmapped_cell(monkeypatch):
    """未映射列的超长信号仍按非事实忽略，不能变成解析错误。"""
    from app.services import import_safety

    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD + ["临时说明"],
        line_headers=_BXD_LINE,
        rows=[{"head": [
            "BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
            "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
            "800", "800", "现金", "2026-07-27", "", "已结束",
            "BXD-HEAD-1", "已结束", "",
        ], "lines": []}],
    )
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    row: list = [None] * (len(_BXD_HEAD) + 1 + len(_BXD_LINE))
    row[len(_BXD_HEAD)] = "y" * 4097
    ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    monkeypatch.setattr(import_safety, "STREAM_THRESHOLD_BYTES", 10)
    parsed = docs.parse_doc_workbook(
        "bxd_expense", buffer.getvalue(), "费用报销支付单.xlsx")
    assert len(parsed["heads"]) == 1
    assert parsed["heads"][0].values["备注"] is None


def _inline_string_xlsx(value: str, *, rich: bool) -> bytes:
    """同一份最小 xlsx 源：A1 为普通 inlineStr 或多段富文本 inlineStr。"""
    if rich:
        half = len(value) // 2
        body = "".join(
            f'<r><t xml:space="preserve">{escape(part)}</t></r>'
            for part in (value[:half], value[half:])
        )
    else:
        body = f'<t xml:space="preserve">{escape(value)}</t>'
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{main}"><sheetData><row r="1">'
        f'<c r="A1" t="inlineStr"><is>{body}</is></c>'
        "</row></sheetData></worksheet>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
        '<sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
        "</sheets></workbook>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{pkg}">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{pkg}">'
        f'<Relationship Id="rId1" Type="{rel}/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()


@pytest.mark.parametrize("rich", [False, True], ids=["plain-inline", "rich-inline"])
@pytest.mark.parametrize("length", [4096, 4097])
def test_stream_rows_inline_strings_match_openpyxl(rich, length):
    """同一份文件的 ordinary/rich inlineStr 在 4096/4097 边界与 openpyxl 一致。"""
    from app.services import import_safety

    value = "A" * (length // 2) + "B" * (length - length // 2)
    data = _inline_string_xlsx(value, rich=rich)
    expected = load_workbook(io.BytesIO(data)).active["A1"].value
    assert str(expected) == value

    signaled = list(import_safety.stream_first_sheet_rows(
        data, signal_oversized_text=True))
    default = list(import_safety.stream_first_sheet_rows(data))
    if length <= import_safety.MAX_CELL_TEXT:
        assert signaled[0][0] == expected
        assert default[0][0] == expected
    else:
        marker = signaled[0][0]
        assert getattr(marker, "oversized_text_length", None) == length
        assert bytes(marker) == b""
        assert default == []


def test_stream_rows_signal_oversized_text_is_opt_in():
    """默认仍剥离超长单元格（图片政策）；显式信号只带长度，不回传原文。"""
    from app.services import import_safety

    wb = Workbook()
    ws = wb.active
    ws.append(["标签", "x" * 4097])
    buffer = io.BytesIO()
    wb.save(buffer)
    default_rows = list(import_safety.stream_first_sheet_rows(buffer.getvalue()))
    assert default_rows[0] == ("标签",)
    signaled = list(import_safety.stream_first_sheet_rows(
        buffer.getvalue(), signal_oversized_text=True))
    marker = signaled[0][1]
    assert isinstance(marker, bytes)
    assert marker.oversized_text_length == 4097
    assert bytes(marker) == b""


def test_apply_bxd_is_raw_only(db, front_stock_seed):
    data = _doc_workbook(
        sheet_title="费用报销_支付单",
        head_headers=_BXD_HEAD,
        line_headers=_BXD_LINE,
        rows=[{
            "head": ["BXD-20260721-0019", "罗汇康", "维保费用", "外援费用",
                     "XSDD-20260203-0029", "", "新华三集团", "李呈辉",
                     "800", "800", "现金", "2026-07-27", "", "已结束", "BXD-HEAD-1", "已结束"],
            "lines": [["外援费用", "1", "800", "", "BXD-LID-1", "1"]],
        }],
    )
    parsed = docs.parse_doc_workbook("bxd_expense", data, "费用报销支付单.xlsx")
    batch_id = docs.store_preview(db, parsed, "合成管理员", idempotency_key="doc-test-key-0001")
    summary = docs.apply_batch(db, batch_id, "合成管理员")
    assert summary["canonical_effect"] == "pending_c4_expense_reconcile"


def test_parse_rejects_unknown_type():
    with pytest.raises(docs.DocParseError):
        docs.parse_doc_workbook("other_type", b"", "x.xlsx")


def test_stream_rows_resolve_shared_strings_and_visible_sheet():
    """流式解析还原 sharedStrings 文本并按 workbook 关系取第一个可见 sheet。"""
    from io import BytesIO

    from app.services import import_safety

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["入库单号", "项目名称"])
    ws.append(["RKD-20260806-0010", "DOC测试项目"])
    ws.append(["RKD-20260806-0011", "DOC测试项目"])  # 重复字符串 → sharedStrings
    buffer = BytesIO()
    wb.save(buffer)
    rows = list(import_safety.stream_first_sheet_rows(buffer.getvalue()))
    assert rows[0][:2] == ("入库单号", "项目名称")
    assert rows[1][:2] == ("RKD-20260806-0010", "DOC测试项目")
    assert rows[2][:2] == ("RKD-20260806-0011", "DOC测试项目")


def test_parse_doc_streaming_branch_matches_normal_parse(db, monkeypatch):
    """超过阈值的文件走流式分支，结果与普通模式一致（C5 大文件路径）。"""
    from app.services import import_safety

    data = _doc_workbook(
        sheet_title="Sheet1",
        head_headers=_RETURN_HEAD,
        line_headers=_RETURN_LINE,
        rows=[{
            "head": ["维保返件", "其他退回", "备件", "2026-08-03", "新华三集团",
                     "DOC测试项目", "XSDD-20260203-0029", "WBDD-20260702-0014", "",
                     "广州仓", "已生效", "", "RKN-001", "HEAD-1"],
            "lines": [
                ["", "02311AYV", "", "成品", "", "", "2", "LID-1", "1", ""],
            ],
        }],
    )
    normal = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    monkeypatch.setattr(import_safety, "STREAM_THRESHOLD_BYTES", 10)
    streamed = docs.parse_doc_workbook("return_order", data, "退货返库单.xlsx")
    assert streamed["file_hash"] == normal["file_hash"]
    assert streamed["line_count"] == normal["line_count"]
    normal_head = normal["heads"][0]
    streamed_head = streamed["heads"][0]
    assert streamed_head.values == normal_head.values
    assert [line.values for line in streamed_head.lines] == [
        line.values for line in normal_head.lines
    ]


def test_stream_rows_skips_hidden_first_sheet():
    """第一个 sheet 隐藏、第二个可见 → 流式必须选可见 sheet（round-5 Blocker 11）。"""
    from io import BytesIO

    from app.services import import_safety

    wb = Workbook()
    hidden = wb.active
    hidden.title = "Secret"
    hidden.sheet_state = "hidden"
    hidden.append(["SECRET-HIDDEN"])
    visible = wb.create_sheet("Visible")
    visible.append(["VISIBLE-FIRST"])
    buffer = BytesIO()
    wb.save(buffer)
    rows = list(import_safety.stream_first_sheet_rows(buffer.getvalue()))
    assert rows[0][0] == "VISIBLE-FIRST"
