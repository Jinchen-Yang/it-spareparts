"""AB-3：报销/回款往返工作簿（F3 改判并入 v1）。

口径出处：`docs/releases/v1.23-addon-pack.md` AB-3 + REQUIREMENTS #8/#30/#31。
"""
import io
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from app import permissions
from app.auth import hash_password
from app.main import app
from app.models.maintenance import FProjectExpense
from app.models.maintenance_project import (
    MaintenanceProject,
    MaintenanceProjectContract,
    MaintenanceProjectUserAssignment,
)
from app.models.maintenance_project_operations import (
    MaintenanceCollectionSnapshot,
    MaintenanceProjectExpenseAttribution,
    MaintenanceProjectOperationAudit,
)
from app.models.system import SysImportBatch, SysUser
from app.services import maintenance_expense_collection_workbook as wbk
from app.services import maintenance_project_operations as operations

_PASSWORD = "synthetic-wbk-password-1"
_BASE = "/api/maintenance/projects/stable"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _client(
    db,
    *,
    username,
    overrides,
    assign_existing_projects: bool = True,
) -> TestClient:
    base = permissions.effective("readonly", None)
    user = SysUser(
        username=username, role="readonly", display_name=username,
        password_hash=hash_password(_PASSWORD), is_active=True,
        template_code="readonly", template_version=1, template_perms=base,
        perm_overrides=overrides,
        permissions=permissions.effective_from_snapshot(base, overrides))
    db.add(user)
    db.flush()
    if assign_existing_projects:
        for project_id in db.scalars(select(MaintenanceProject.project_id)):
            db.add(MaintenanceProjectUserAssignment(
                assignment_id=str(uuid.uuid4()),
                project_id=project_id,
                responsibility_type="viewer",
                user_id=user.id,
                version=1,
                assigned_by="synthetic-workbook-test",
                assignment_reason="往返工作簿测试项目可见范围",
            ))
    db.commit()
    client = TestClient(app)
    login = client.post("/api/auth/login",
                        json={"username": username, "password": _PASSWORD})
    assert login.status_code == 200, login.text
    client.headers["Authorization"] = f"Bearer {login.json()['token']}"
    return client


def uploader(
    db,
    username="wbk-uploader",
    *,
    assign_existing_projects: bool = True,
) -> TestClient:
    return _client(db, username=username, overrides={
        "page_maintenance": True, "data_purchase_cost": True, "data_profit": True,
        "action_maintenance_expense_collection_upload": True},
        assign_existing_projects=assign_existing_projects)


def reader(
    db,
    username="wbk-reader",
    *,
    assign_existing_projects: bool = True,
) -> TestClient:
    """能看金额但不能传（只读对账）。"""
    return _client(db, username=username, overrides={
        "page_maintenance": True, "data_purchase_cost": True, "data_profit": True},
        assign_existing_projects=assign_existing_projects)


@pytest.fixture()
def project(db):
    proj = MaintenanceProject(project_id=str(uuid.uuid4()), project_code="合成项目A",
                              display_name="合成项目A", lifecycle_status="ongoing")
    db.add(proj)
    db.flush()
    db.add(MaintenanceProjectContract(
        project_contract_id=str(uuid.uuid4()), project_id=proj.project_id,
        contract_id="C-1", contract_no="HT-001",
        amount_inc_tax=Decimal("100000.00"), included_in_total=True,
        status_mapping_state="mapped", status_mapping_version="v1",
        effective_from=date(2026, 1, 1), source="ledger", version=1))
    db.commit()
    return proj


def _expense(db, *, raw_line_id="BXD-1#1", contract_no="HT-001",
             ex_tax="100.00"):
    batch = SysImportBatch(filename="e.xlsx", file_type="maintenance",
                           file_hash=uuid.uuid4().hex * 2, status="success")
    db.add(batch)
    db.flush()
    expense = FProjectExpense(
        raw_line_id=raw_line_id, bxd_no="BXD-20260101-1", line_no=1,
        data_status="已结束", expense_date=date(2026, 7, 1), person="张三",
        expense_type="差旅", fee_category="交通", reason="现场维保",
        linked_sales_order_no=contract_no,
        amount=Decimal(ex_tax), amount_ex_tax=Decimal(ex_tax),
        amount_inc_tax=(Decimal(ex_tax) * Decimal("1.13")).quantize(Decimal("0.01")),
        tax_basis="ex", tax_rate_used=Decimal("0.13"), import_batch_id=batch.id)
    db.add(expense)
    contract = db.scalars(select(MaintenanceProjectContract).where(
        MaintenanceProjectContract.contract_no == contract_no
    )).one()
    db.add(MaintenanceProjectExpenseAttribution(
        expense_id=f"bxd:{raw_line_id}",
        project_id=contract.project_id,
        project_contract_id=contract.project_contract_id,
        raw_expense_line_id=expense.raw_line_id,
        expense_ref=f"{expense.bxd_no}#{expense.line_no}",
        expense_date=expense.expense_date,
        applicant=expense.person,
        category=expense.fee_category,
        expense_reason=expense.reason,
        amount_ex_tax=expense.amount_ex_tax,
        amount_inc_tax=expense.amount_inc_tax,
        tax_rate_used=Decimal("0.13"),
        raw_status=expense.data_status,
        status_mapping_state="mapped",
        normalized_status="approved",
        status_mapping_version="synthetic-expense-workbook",
        ownership_mapping_state="mapped",
        ownership_mapping_version="synthetic-expense-workbook",
        version=1,
    ))
    db.commit()


def _download(client, project) -> bytes:
    resp = client.get(f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith(_XLSX)
    return resp.content


def _upload(client, project, content: bytes, *, action="apply"):
    return client.post(
        f"{_BASE}/{project.project_id}/expense-collection-workbook/{action}",
        files={"file": ("wbk.xlsx", io.BytesIO(content), _XLSX)})


# ---------- 导出 ----------

def test_workbook_has_exactly_the_two_signed_sheets(db, project):
    _expense(db)
    wb = load_workbook(io.BytesIO(_download(uploader(db), project)))
    # AB-3「合二为一」：一个文件两张 sheet；不得顺带导出冻结的 v3 其余四表
    assert wb.sheetnames[:2] == [wbk.SHEET_EXPENSE, wbk.SHEET_COLLECTION]
    visible = [n for n in wb.sheetnames if wb[n].sheet_state == "visible"]
    assert visible == [wbk.SHEET_EXPENSE, wbk.SHEET_COLLECTION]
    assert [c.value for c in wb[wbk.SHEET_COLLECTION][1]][:4] == [
        "操作", "合同编号", "报告月份", "累计回款金额(含税)"]


def test_download_requires_profit_visibility_but_not_upload_action(db, project):
    """只读对账的人应当能把表拉下来核对，不必为此获得写权限。"""
    assert reader(db).get(
        f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx"
    ).status_code == 200
    # data_profit 在 readonly 模板里默认是 True，必须显式关掉才测得到这条门
    no_money = _client(db, username="wbk-nomoney",
                       overrides={"page_maintenance": True, "data_profit": False})
    assert no_money.get(
        f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx"
    ).status_code == 403


def test_unknown_project_returns_404_for_scoped_account(db):
    assert uploader(db, "wbk-404").get(
        f"{_BASE}/{uuid.uuid4()}/expense-collection-workbook.xlsx"
    ).status_code == 404


@pytest.mark.parametrize("action", ["download", "validate", "apply"])
def test_unassigned_account_cannot_access_any_workbook_route(db, project, action):
    """下载、预演、应用必须共用同一项目行权限，不能只封写端。"""
    authorized = uploader(db, f"wbk-scope-source-{action}")
    content = _download(authorized, project)
    denied = uploader(
        db,
        f"wbk-scope-denied-{action}",
        assign_existing_projects=False,
    )
    if action == "download":
        response = denied.get(
            f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx"
        )
    else:
        response = _upload(denied, project, content, action=action)
    assert response.status_code == 403


# ---------- 报销：未税可改，含税由系统算 ----------

def test_expense_inc_tax_is_computed_not_accepted_from_the_sheet(db, project):
    """REQUIREMENTS #8：正式金额列=含税，由未税×1.13 算出，不接受人工直填。"""
    _expense(db, ex_tax="100.00")
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.cell(row=2, column=8, value=200)        # 未税改成 200
    ws.cell(row=2, column=9, value=999999)     # 含税列乱填，应被忽略
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())
    assert resp.status_code == 200, resp.text
    assert resp.json()["expense_updates"] == 1
    db.expire_all()
    expense = db.execute(select(FProjectExpense)).scalars().one()
    assert expense.amount_ex_tax == Decimal("200.00")
    assert expense.amount_inc_tax == Decimal("226.00")   # 200 × 1.13，不是 999999
    assert expense.tax_basis == "ex"


def test_negative_reversal_preserves_inc_tax_source_basis(db, project):
    """冲销允许负数；编辑展示未税值时仍保留来源的含税金额口径。"""
    _expense(db, ex_tax="100.00")
    expense = db.execute(select(FProjectExpense)).scalars().one()
    attribution = db.get(
        MaintenanceProjectExpenseAttribution, f"bxd:{expense.raw_line_id}"
    )
    expense.tax_basis = "inc"
    expense.amount = Decimal("113.00")
    attribution.tax_basis = "inc"
    db.commit()

    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.cell(row=2, column=8, value=-200)
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())

    assert resp.status_code == 200, resp.text
    db.expire_all()
    expense = db.execute(select(FProjectExpense)).scalars().one()
    attribution = db.get(
        MaintenanceProjectExpenseAttribution, f"bxd:{expense.raw_line_id}"
    )
    assert expense.tax_basis == "inc"
    assert expense.amount == Decimal("-226.00")
    assert expense.amount_ex_tax == Decimal("-200.00")
    assert expense.amount_inc_tax == Decimal("-226.00")
    assert attribution.tax_basis == "inc"
    assert attribution.amount_ex_tax == Decimal("-200.00")
    assert attribution.amount_inc_tax == Decimal("-226.00")


def test_manual_expense_row_without_entity_id_is_created(db, project):
    """人工回填兼容：空实体 ID 的完整报销行由后端生成稳定键并新增。"""
    _expense(db)
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.append(["BXD-NEW", "2026-07-02", "李四", "差旅", "交通", "编的",
               "HT-001", 50, "", "已结束"])
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())
    assert resp.status_code == 200, resp.text
    assert resp.json()["expense_creates"] == 1
    rows = db.scalars(select(FProjectExpense).order_by(FProjectExpense.id)).all()
    assert len(rows) == 2
    assert rows[1].bxd_no == "BXD-NEW"
    assert rows[1].amount_ex_tax == Decimal("50.00")
    assert rows[1].raw_line_id.startswith("EXP:")
    attribution = db.get(
        MaintenanceProjectExpenseAttribution,
        f"bxd:{rows[1].raw_line_id}",
    )
    assert attribution is not None
    assert attribution.project_id == project.project_id


def test_manual_expenses_and_collection_round_half_cent_away_from_zero(db, project):
    _expense(db)
    wb = load_workbook(io.BytesIO(wbk.build_workbook(db, project_id=project.project_id)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws["H2"] = "-1.005"
    ws.append(["BXD-NEW", "2026-07-02", "李四", "差旅", "交通", "现场",
               "HT-001", 1.005, "", "已结束"])
    wb[wbk.SHEET_COLLECTION].append(["CREATE", "HT-001", "2026-07", "1.005"])
    plan = wbk.validate_partial(db, project_id=project.project_id, workbook=wb)
    assert [(item.is_create, item.amount_ex_tax, item.amount_inc_tax)
            for item in plan.expense_updates] == [
        (False, Decimal("-1.01"), Decimal("-1.14")),
        (True, Decimal("1.01"), Decimal("1.14")),
    ]
    assert plan.collection_ops[0].cumulative_amount == Decimal("1.01")


def test_replaying_blank_id_expense_keeps_old_half_even_identity(db, project):
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.append(["BXD-OLD", "2026-07-02", "李四", "差旅", "交通", "现场",
               "HT-001", "1.00", "", "已结束"])
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, project, buf.getvalue()).status_code == 200
    # 旧文件的 1.005 生成过同一个 1.00 行标识，不能再创建另一个 1.01。
    ws.cell(row=ws.max_row, column=8, value="1.005")
    plan = wbk.validate_partial(db, project_id=project.project_id, workbook=wb)
    assert not plan.expense_updates
    ws.cell(row=ws.max_row, column=11, value="仅更新旧备注")
    plan = wbk.validate_partial(db, project_id=project.project_id, workbook=wb)
    update, = plan.expense_updates
    assert update.amount_ex_tax is None and update.amount_inc_tax is None
    wbk.apply(db, plan, operated_by="legacy", import_batch_id=str(uuid.uuid4()))
    db.expire_all()
    expense = db.scalars(select(FProjectExpense)).one()
    assert expense.remark == "仅更新旧备注"
    assert expense.amount_ex_tax == Decimal("1.00")
    assert expense.amount_inc_tax == Decimal("1.13")


def test_blank_id_expense_rejects_two_matches_at_validation_and_apply(db, project):
    client = uploader(db)
    content = _download(client, project)

    def payload(amount, remark):
        wb = load_workbook(io.BytesIO(content))
        # 无单号的手工费用用行标识作 expense_ref，可在同一项目里并存。
        wb[wbk.SHEET_EXPENSE].append([
            "", "2026-07-02", "李四", "差旅", "交通", "现场",
            "HT-001", amount, "", "已结束", remark,
        ])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    assert _upload(client, project, payload("1.01", "乙")).status_code == 200
    replay = payload("1.005", "甲")
    plan = wbk.validate(db, project_id=project.project_id, data=replay)
    assert len(plan.expense_updates) == 1 and not plan.expense_updates[0].is_create
    assert _upload(client, project, payload("1.00", "甲")).status_code == 200

    with pytest.raises(wbk.WorkbookError) as exc:
        wbk.apply(db, plan, operated_by="recheck", import_batch_id=str(uuid.uuid4()))
    assert exc.value.code == "ambiguous_expense"
    db.rollback()
    rejected = _upload(client, project, replay)
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail["code"] == "ambiguous_expense"
    assert "带行标识" in detail["message"] and "两位小数" in detail["message"]
    db.expire_all()
    assert db.execute(select(FProjectExpense.amount_ex_tax, FProjectExpense.remark)
                      .order_by(FProjectExpense.amount_ex_tax)).all() == [
        (Decimal("1.00"), "甲"), (Decimal("1.01"), "乙"),
    ]
    exact = _upload(client, project, payload("1.01", "乙改"))
    assert exact.status_code == 200 and exact.json()["expense_updates"] == 1


@pytest.mark.parametrize("amounts", [("1.00", "1.005"), ("1.005", "1.00")])
def test_blank_id_half_cent_overlap_in_first_upload_is_order_independent(db, project, amounts):
    client = uploader(db)
    content = _download(client, project)

    def payload(prices):
        wb = load_workbook(io.BytesIO(content))
        for amount, remark in zip(prices, ("甲", "乙")):
            wb[wbk.SHEET_EXPENSE].append([
                "", "2026-07-02", "李四", "差旅", "交通", "现场",
                "HT-001", amount, "", "已结束", remark,
            ])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    rejected = _upload(client, project, payload(amounts))
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "ambiguous_expense"
    assert not db.scalars(select(FProjectExpense)).all()

    exact = payload(("1.00", "1.01"))
    created = _upload(client, project, exact)
    assert created.status_code == 200 and created.json()["expense_creates"] == 2
    replay = _upload(client, project, exact)
    assert replay.status_code == 200
    assert replay.json()["expense_creates"] == replay.json()["expense_updates"] == 0
    assert len(db.scalars(select(FProjectExpense)).all()) == 2


@pytest.mark.parametrize("raw", ["999999999999.995", "-999999999999.995",
                                 "900000000000", "NaN", "Infinity"])
def test_manual_expense_validates_rounded_and_tax_inclusive_range(db, project, raw):
    wb = load_workbook(io.BytesIO(wbk.build_workbook(db, project_id=project.project_id)))
    wb[wbk.SHEET_EXPENSE].append(["BXD", "2026-07-02", "", "", "", "", "HT-001", raw])
    with pytest.raises(wbk.WorkbookError) as exc:
        wbk.validate_partial(db, project_id=project.project_id, workbook=wb)
    assert exc.value.code == "invalid_amount"


def test_shared_current_contract_hides_expense_from_workbook_and_rows_api(db, project):
    """同一 XSDD 被两个项目当前占用时，合同号不能再充当项目授权边界。"""
    _expense(db)
    other = MaintenanceProject(
        project_id=str(uuid.uuid4()), project_code="合成项目B",
        display_name="合成项目B", lifecycle_status="ongoing",
    )
    db.add(other)
    db.flush()
    db.add(MaintenanceProjectContract(
        project_contract_id=str(uuid.uuid4()), project_id=other.project_id,
        contract_id="C-SHARED-B", contract_no="HT-001",
        amount_inc_tax=Decimal("1.00"), included_in_total=True,
        status_mapping_state="mapped", status_mapping_version="v1",
        effective_from=date(2026, 1, 1), source="ledger", version=1,
    ))
    db.commit()

    client = uploader(db, "shared-contract-reader")
    workbook = load_workbook(io.BytesIO(_download(client, project)))
    assert workbook[wbk.SHEET_EXPENSE].max_row == 1
    response = client.get(
        f"{_BASE}/{project.project_id}/expense-rows",
    )
    assert response.status_code == 200, response.text
    assert response.json()["rows"] == []


def test_crafted_foreign_raw_line_id_is_rejected_at_validation(db, project):
    other = MaintenanceProject(
        project_id=str(uuid.uuid4()), project_code="合成项目B",
        display_name="合成项目B", lifecycle_status="ongoing",
    )
    db.add(other)
    db.flush()
    db.add(MaintenanceProjectContract(
        project_contract_id=str(uuid.uuid4()), project_id=other.project_id,
        contract_id="C-B", contract_no="HT-002",
        amount_inc_tax=Decimal("1.00"), included_in_total=True,
        status_mapping_state="mapped", status_mapping_version="v1",
        effective_from=date(2026, 1, 1), source="ledger", version=1,
    ))
    db.commit()
    _expense(db, raw_line_id="FOREIGN-BXD#1", contract_no="HT-002")

    client = uploader(db, "foreign-expense-crafter")
    workbook = load_workbook(io.BytesIO(_download(client, project)))
    row = ["BXD-FOREIGN", "2026-07-01", "外部", "差旅", "交通", "越权",
           "HT-001", 999, "", "已结束", ""]
    workbook[wbk.SHEET_EXPENSE].append(row + ["FOREIGN-BXD#1"])
    payload = io.BytesIO()
    workbook.save(payload)

    response = _upload(client, project, payload.getvalue(), action="validate")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "expense_not_in_project"


def test_apply_rechecks_expense_attribution_after_validation(db, project):
    _expense(db, ex_tax="100.00")
    workbook = load_workbook(io.BytesIO(wbk.build_workbook(
        db, project_id=project.project_id)))
    workbook[wbk.SHEET_EXPENSE].cell(row=2, column=8, value=250)
    payload = io.BytesIO()
    workbook.save(payload)
    plan = wbk.validate(db, project_id=project.project_id, data=payload.getvalue())

    other = MaintenanceProject(
        project_id=str(uuid.uuid4()), project_code="归因改派项目",
        display_name="归因改派项目", lifecycle_status="ongoing",
    )
    db.add(other)
    db.flush()
    other_contract = MaintenanceProjectContract(
        project_contract_id=str(uuid.uuid4()),
        project_id=other.project_id,
        contract_id=f"C-{uuid.uuid4().hex[:8]}",
        contract_no="HT-OTHER",
        amount_inc_tax=Decimal("100000.00"),
        included_in_total=True,
        status_mapping_state="mapped",
        status_mapping_version="synthetic-scope-recheck",
        effective_from=date(2026, 1, 1),
        source="synthetic-test",
        version=1,
    )
    db.add(other_contract)
    attribution = db.get(MaintenanceProjectExpenseAttribution, "bxd:BXD-1#1")
    attribution.project_id = other.project_id
    attribution.project_contract_id = other_contract.project_contract_id
    raw_expense = db.scalar(select(FProjectExpense).where(
        FProjectExpense.raw_line_id == "BXD-1#1",
    ))
    raw_expense.linked_sales_order_no = other_contract.contract_no
    db.commit()

    with pytest.raises(wbk.WorkbookError) as raised:
        wbk.apply(
            db,
            plan,
            operated_by="scope-recheck",
            import_batch_id=str(uuid.uuid4()),
        )
    assert raised.value.code == "expense_not_in_project"
    db.rollback()
    db.expire_all()
    expense = db.scalar(select(FProjectExpense).where(
        FProjectExpense.raw_line_id == "BXD-1#1"))
    assert expense.amount_ex_tax == Decimal("100.00")


def test_blank_amount_leaves_the_row_untouched(db, project):
    _expense(db, ex_tax="100.00")
    client = uploader(db)
    content = _download(client, project)
    assert _upload(client, project, content).json()["expense_updates"] == 0
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().one().amount_ex_tax \
        == Decimal("100.00")


def test_standalone_apply_bumps_project_workbook_revision_once(db, project):
    """04/05 standalone writes invalidate older project-workbook snapshots."""

    _expense(db, ex_tax="100.00")
    state = operations.get_or_create_workbook_state(
        db, project_id=project.project_id)
    db.commit()
    before = state.revision

    client = uploader(db, "revision-standalone")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    wb[wbk.SHEET_EXPENSE].cell(row=2, column=8, value=125)
    buf = io.BytesIO()
    wb.save(buf)
    response = _upload(client, project, buf.getvalue())
    assert response.status_code == 200, response.text

    db.expire_all()
    state = operations.get_or_create_workbook_state(
        db, project_id=project.project_id)
    assert state.revision == before + 1


# ---------- 回款：月度累计快照 ----------

def test_collection_create_appends_monthly_cumulative_snapshot(db, project):
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    ws.cell(row=2, column=1, value="CREATE")
    ws.cell(row=2, column=2, value="HT-001")
    ws.cell(row=2, column=3, value="2026-07")
    ws.cell(row=2, column=4, value=30000)
    ws.cell(row=2, column=5, value="SK-001")
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())
    assert resp.status_code == 200, resp.text
    assert resp.json()["collection_creates"] == 1
    snapshot = db.execute(select(MaintenanceCollectionSnapshot)).scalars().one()
    assert snapshot.report_month == date(2026, 7, 1)
    assert snapshot.cumulative_amount == Decimal("30000.00")
    assert snapshot.status == "confirmed" and snapshot.source == "workbook"
    assert snapshot.import_batch_id is not None


def test_reupload_overwrites_the_same_month(db, project):
    """「上传覆盖」：同合同同月份再传一次是改写累计额，不是追加第二条。"""
    client = uploader(db)

    def _send(amount):
        wb = load_workbook(io.BytesIO(_download(client, project)))
        ws = wb[wbk.SHEET_COLLECTION]
        row = ws.max_row + 1 if ws.cell(row=2, column=2).value else 2
        ws.cell(row=row, column=1, value="CREATE")
        ws.cell(row=row, column=2, value="HT-001")
        ws.cell(row=row, column=3, value="2026-07")
        ws.cell(row=row, column=4, value=amount)
        buf = io.BytesIO()
        wb.save(buf)
        return _upload(client, project, buf.getvalue())

    assert _send(30000).status_code == 200
    assert _send(45000).status_code == 200
    snapshots = db.execute(select(MaintenanceCollectionSnapshot)).scalars().all()
    assert len(snapshots) == 1
    db.expire_all()
    assert snapshots[0].cumulative_amount == Decimal("45000.00")


def test_void_marks_snapshot_void_rather_than_deleting(db, project):
    """缺行 ≠ 删除：作废必须显式写 VOID，且留痕不物理删。"""
    contract = db.execute(select(MaintenanceProjectContract)).scalars().one()
    db.add(MaintenanceCollectionSnapshot(
        collection_id=str(uuid.uuid4()), project_id=project.project_id,
        project_contract_id=contract.project_contract_id,
        report_month=date(2026, 6, 1), cumulative_amount=Decimal("10000.00"),
        status="confirmed", source="legacy", version=1))
    db.commit()
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    ws.cell(row=2, column=1, value="VOID")
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, project, buf.getvalue()).status_code == 200
    db.expire_all()
    snapshot = db.execute(select(MaintenanceCollectionSnapshot)).scalars().one()
    assert snapshot.status == "void"          # 仍在库，只是作废


_REORDERED_COLLECTION_HEADERS = (
    "累计回款金额(含税)", "合同编号", "备注", "报告月份",
    "操作", "状态(系统)", "回款凭证号",
)


def _reordered_collection_workbook(*rows: dict) -> bytes:
    """05 表列顺序与导出模板不同，报告月份写成真实 xlsx 日期（yyyy-mm 显示）。"""
    wb = Workbook()
    expense = wb.active
    expense.title = wbk.SHEET_EXPENSE
    expense.append(list(wbk._EXPENSE_HEADERS) + [wbk.RAW_LINE_ID_HEADER])
    ws = wb.create_sheet(wbk.SHEET_COLLECTION)
    ws.append(list(_REORDERED_COLLECTION_HEADERS))
    for values in rows:
        ws.append([values.get(name, "") for name in _REORDERED_COLLECTION_HEADERS])
        month_cell = ws.cell(
            row=ws.max_row,
            column=_REORDERED_COLLECTION_HEADERS.index("报告月份") + 1)
        if isinstance(month_cell.value, datetime):
            month_cell.number_format = "yyyy-mm"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("operation", ["CREATE", "UPDATE", "VOID"])
def test_collection_month_reads_real_date_cell_with_reordered_columns(
    db, project, operation,
):
    """Excel 日期格（yyyy-mm 显示）不能先字符串化成带时分秒的文本。"""
    if operation != "CREATE":
        _seed_confirmed_snapshots(db, project, (date(2026, 7, 1), "20000.00"))
    client = uploader(db, f"date-cell-{operation.lower()}")
    content = _reordered_collection_workbook({
        "操作": operation,
        "合同编号": "HT-001",
        "报告月份": datetime(2026, 7, 1),
        "累计回款金额(含税)": 25000,
    })
    resp = _upload(client, project, content)
    assert resp.status_code == 200, resp.text
    db.expire_all()
    snapshot = db.execute(select(MaintenanceCollectionSnapshot)).scalar_one()
    assert snapshot.report_month == date(2026, 7, 1)
    if operation == "VOID":
        assert snapshot.status == "void"
        assert snapshot.cumulative_amount == Decimal("20000.00")
    else:
        assert snapshot.cumulative_amount == Decimal("25000.00")


def test_collection_month_rejects_invalid_text_after_column_reorder(db, project):
    client = uploader(db, "date-cell-invalid")
    content = _reordered_collection_workbook({
        "操作": "CREATE",
        "合同编号": "HT-001",
        "报告月份": "2026-13",
        "累计回款金额(含税)": 25000,
    })
    resp = _upload(client, project, content)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "invalid_month"


def test_contract_outside_the_project_is_rejected(db, project):
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    ws.cell(row=2, column=1, value="CREATE")
    ws.cell(row=2, column=2, value="HT-别人家的")
    ws.cell(row=2, column=3, value="2026-07")
    ws.cell(row=2, column=4, value=100)
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "contract_not_found"


def test_one_bad_row_rejects_the_whole_file(db, project):
    """整份拒绝：静默跳过一行 = 操作者以为改了、实际没改，比报错难发现。"""
    _expense(db, ex_tax="100.00")
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    wb[wbk.SHEET_EXPENSE].cell(row=2, column=8, value=250)      # 合法改动
    ws = wb[wbk.SHEET_COLLECTION]
    ws.cell(row=2, column=1, value="CREATE")
    ws.cell(row=2, column=2, value="HT-001")
    ws.cell(row=2, column=3, value="不是月份")                   # 非法
    ws.cell(row=2, column=4, value=100)
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, project, buf.getvalue()).status_code == 422
    db.expire_all()
    # 合法的那一行也必须没有落库
    assert db.execute(select(FProjectExpense)).scalars().one().amount_ex_tax \
        == Decimal("100.00")


def test_validate_is_side_effect_free(db, project):
    _expense(db, ex_tax="100.00")
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    wb[wbk.SHEET_EXPENSE].cell(row=2, column=8, value=777)
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue(), action="validate")
    assert resp.status_code == 200 and resp.json()["expense_updates"] == 1
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().one().amount_ex_tax \
        == Decimal("100.00")


# ---------- 权限 ----------

def test_upload_requires_the_dedicated_action_key(db, project):
    """WBDD-only 账号传不了（AB-3 权限要求）。"""
    content = _download(uploader(db, "wbk-up2"), project)
    assert _upload(reader(db, "wbk-read2"), project, content).status_code == 403
    wbdd_only = _client(db, username="wbk-wbddonly", overrides={
        "page_maintenance": True, "action_maintenance_wbdd_import": True})
    assert _upload(wbdd_only, project, content).status_code == 403


def test_unauthenticated_is_401(db, project):
    anon = TestClient(app)
    assert anon.get(
        f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx"
    ).status_code == 401


def test_non_xlsx_upload_is_415(db, project):
    client = uploader(db, "wbk-415")
    resp = client.post(
        f"{_BASE}/{project.project_id}/expense-collection-workbook/apply",
        files={"file": ("x.csv", io.BytesIO(b"a,b"), "text/csv")})
    assert resp.status_code == 415


# ---------- #47：报销备注列 ----------

def test_expense_sheet_has_editable_remark_column(db, project):
    _expense(db)
    wb = load_workbook(io.BytesIO(_download(uploader(db, "rmk-1"), project)))
    # 表头行末尾是隐藏的行标识列；按名字取位置而不是取 [-1]
    headers = [c.value for c in wb[wbk.SHEET_EXPENSE][1]]
    assert "备注" in headers
    remark_col = headers.index("备注") + 1
    assert remark_col == len(wbk._EXPENSE_HEADERS)
    # 黄底＝可编辑（与未税金额同色），与只读列区分
    ws = wb[wbk.SHEET_EXPENSE]
    assert ws.cell(row=1, column=remark_col).fill.fgColor.rgb \
        == ws.cell(row=1, column=8).fill.fgColor.rgb
    # 2026-08-17 全面放开：除「含税金额(系统计算)」外所有列黄底可改（支持手工新增报销）。
    # 只读仅剩含税金额列（第 9 列），备注黄底应与它不同色。
    assert ws.cell(row=1, column=remark_col).fill.fgColor.rgb \
        != ws.cell(row=1, column=9).fill.fgColor.rgb


def test_expense_sheet_names_hidden_identity_column(db, project):
    _expense(db)
    wb = load_workbook(io.BytesIO(_download(uploader(db, "id-col"), project)))
    ws = wb[wbk.SHEET_EXPENSE]
    id_col = len(wbk._EXPENSE_HEADERS) + 1
    assert ws.cell(row=1, column=id_col).value == wbk.RAW_LINE_ID_HEADER
    assert ws.column_dimensions[ws.cell(row=1, column=id_col).column_letter].hidden


def test_validate_rejects_duplicate_expense_header(db, project):
    _expense(db)
    content = _download(uploader(db, "dup-header"), project)
    wb = load_workbook(io.BytesIO(content))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.cell(row=1, column=len(wbk._EXPENSE_HEADERS) + 2, value="备注")
    buffer = io.BytesIO()
    wb.save(buffer)
    with pytest.raises(wbk.WorkbookError) as excinfo:
        wbk.validate(db, project_id=project.project_id, data=buffer.getvalue())
    assert excinfo.value.code == "duplicate_header"


def test_validate_rejects_missing_expense_header(db, project):
    _expense(db)
    content = _download(uploader(db, "missing-header"), project)
    wb = load_workbook(io.BytesIO(content))
    remark_col = len(wbk._EXPENSE_HEADERS)
    wb[wbk.SHEET_EXPENSE].cell(row=1, column=remark_col, value="备注X")
    buffer = io.BytesIO()
    wb.save(buffer)
    with pytest.raises(wbk.WorkbookError) as excinfo:
        wbk.validate(db, project_id=project.project_id, data=buffer.getvalue())
    assert excinfo.value.code == "missing_header"


def test_moved_expense_columns_are_read_by_unique_header_name(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.reason = "完整事由"
    expense.remark = "原备注"
    db.commit()
    client = uploader(db, "moved-expense")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    reason_col = list(wbk._EXPENSE_HEADERS).index("支出事由") + 1
    remark_col = list(wbk._EXPENSE_HEADERS).index("备注") + 1
    for row in (1, 2):
        left = ws.cell(row=row, column=reason_col).value
        right = ws.cell(row=row, column=remark_col).value
        ws.cell(row=row, column=reason_col, value=right)
        ws.cell(row=row, column=remark_col, value=left)
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue(), action="validate")
    assert response.status_code == 200, response.text
    assert response.json()["expense_updates"] == 0


def test_inserted_unknown_expense_column_keeps_values_and_identity_aligned(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.reason = "完整事由"
    expense.remark = "原备注"
    db.commit()
    client = uploader(db, "unknown-column")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.insert_cols(3)
    ws.cell(row=1, column=3, value="临时说明")
    ws.cell(row=2, column=3, value="忽略我")
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue(), action="validate")
    assert response.status_code == 200, response.text
    assert response.json()["expense_updates"] == 0


def test_legacy_expense_export_without_named_identity_header_still_reads_id(db, project):
    _expense(db)
    client = uploader(db, "legacy-expense")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    id_col = len(wbk._EXPENSE_HEADERS) + 1
    # openpyxl 的 cell(..., value=None) 不清空既有值，必须直接赋 None。
    ws.cell(row=1, column=id_col).value = None
    assert ws.cell(row=1, column=id_col).value is None
    assert ws.cell(row=2, column=id_col).value == "BXD-1#1"
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue(), action="validate")
    assert response.status_code == 200, response.text
    assert response.json()["expense_updates"] == 0


def test_new_empty_template_has_named_identity_column_and_accepts_a_new_expense_row(
    db, project,
):
    """新导出即使项目没有报销也要写隐藏行标识表头，合法新增路径仍可用。"""
    client = uploader(db, "new-empty-template")
    content = _download(client, project)
    wb = load_workbook(io.BytesIO(content))
    ws = wb[wbk.SHEET_EXPENSE]
    assert ws.max_row == 1
    id_col = len(wbk._EXPENSE_HEADERS) + 1
    assert ws.cell(row=1, column=id_col).value == wbk.RAW_LINE_ID_HEADER
    assert ws.column_dimensions[ws.cell(row=1, column=id_col).column_letter].hidden
    ws.append([
        "BXD-NEW-TEMPLATE", "2026-07-02", "李四", "差旅", "交通", "新模板新增",
        "HT-001", 50, "", "已结束", "",
    ])
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue())
    assert response.status_code == 200, response.text
    assert response.json()["expense_creates"] == 1
    db.expire_all()
    created = db.execute(
        select(FProjectExpense).where(FProjectExpense.bxd_no == "BXD-NEW-TEMPLATE")
    ).scalar_one()
    assert created.amount_ex_tax == Decimal("50.00")
    assert created.raw_line_id.startswith("EXP:")


def test_old_empty_export_template_without_identity_column_is_rejected(db, project):
    """旧版空模板没有隐藏行标识列：失败关闭，要求重新下载新模板。

    不能把既有行当新增（无法证明上传前该文件是空模板）。
    """
    client = uploader(db, "old-empty-template")
    content = _download(client, project)
    wb = load_workbook(io.BytesIO(content))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.delete_cols(len(wbk._EXPENSE_HEADERS) + 1)
    assert [c.value for c in ws[1]] == list(wbk._EXPENSE_HEADERS)
    ws.append([
        "BXD-OLD-TEMPLATE", "2026-07-02", "李四", "差旅", "交通", "旧模板新增",
        "HT-001", 50, "", "已结束", "",
    ])
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue())
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "missing_row_identity"
    assert "重新下载" in detail["message"]
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().all() == []


def test_legacy_export_with_retained_hidden_id_column_updates_existing_row(
    db, project,
):
    """旧版有数据导出保留无名隐藏列：仍按严格有序签名读取并更新既有行。"""
    _expense(db)
    client = uploader(db, "legacy-intact")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    id_col = len(wbk._EXPENSE_HEADERS) + 1
    # openpyxl 的 cell(..., value=None) 不清空既有值，必须直接赋 None。
    ws.cell(row=1, column=id_col).value = None
    assert ws.cell(row=1, column=id_col).value is None
    assert ws.cell(row=2, column=id_col).value == "BXD-1#1"
    ws.cell(row=2, column=len(wbk._EXPENSE_HEADERS), value="旧导出改备注")
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue())
    assert response.status_code == 200, response.text
    assert response.json()["expense_updates"] == 1
    assert response.json()["expense_creates"] == 0
    db.expire_all()
    rows = db.execute(select(FProjectExpense)).scalars().all()
    assert len(rows) == 1
    assert rows[0].raw_line_id == "BXD-1#1"
    assert rows[0].remark == "旧导出改备注"


def test_legacy_reordered_expense_headers_are_rejected(db, project):
    _expense(db)
    client = uploader(db, "legacy-reordered")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    reason_col = list(wbk._EXPENSE_HEADERS).index("支出事由") + 1
    remark_col = list(wbk._EXPENSE_HEADERS).index("备注") + 1
    for row in (1, 2):
        left = ws.cell(row=row, column=reason_col).value
        right = ws.cell(row=row, column=remark_col).value
        ws.cell(row=row, column=reason_col, value=right)
        ws.cell(row=row, column=remark_col, value=left)
    id_col = len(wbk._EXPENSE_HEADERS) + 1
    # openpyxl 的 cell(..., value=None) 不清空既有值，必须直接赋 None。
    ws.cell(row=1, column=id_col).value = None
    assert ws.cell(row=1, column=id_col).value is None
    assert ws.cell(row=2, column=id_col).value == "BXD-1#1"
    assert [c.value for c in ws[1]][:len(wbk._EXPENSE_HEADERS)] != list(
        wbk._EXPENSE_HEADERS)
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue(), action="validate")
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_header"


def test_long_reason_roundtrips_without_truncation_or_overwrite(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    full_reason = "巡检证据" * 90  # 360 字，旧实现导出会截成 120
    expense.reason = full_reason
    db.commit()
    client = uploader(db, "long-reason")
    content = _download(client, project)
    exported = load_workbook(io.BytesIO(content))[wbk.SHEET_EXPENSE]
    reason_col = list(wbk._EXPENSE_HEADERS).index("支出事由") + 1
    assert exported.cell(row=2, column=reason_col).value == full_reason

    response = _upload(client, project, content)
    assert response.status_code == 200, response.text
    assert response.json()["expense_updates"] == 0
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().one().reason == full_reason


def test_export_rejects_reason_over_excel_cell_limit(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.reason = "x" * (wbk.EXCEL_CELL_MAX_CHARS + 1)
    db.commit()
    with pytest.raises(wbk.WorkbookError) as excinfo:
        wbk.build_workbook(db, project_id=project.project_id)
    assert excinfo.value.code == "cell_text_too_long"


def test_download_returns_422_receipt_for_oversized_reason(db, project):
    """导出超长不截断：HTTP 下载返回与 validate 同形的 422 回执，不是 500/空文件。"""
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.reason = "x" * (wbk.EXCEL_CELL_MAX_CHARS + 1)
    db.commit()
    client = uploader(db, "download-too-long")
    response = client.get(
        f"{_BASE}/{project.project_id}/expense-collection-workbook.xlsx")
    assert response.status_code == 422, response.text
    assert response.headers["content-type"].startswith("application/json")
    detail = response.json()["detail"]
    assert detail["code"] == "cell_text_too_long"
    assert str(wbk.EXCEL_CELL_MAX_CHARS) in detail["message"]


def test_remark_roundtrips_into_the_database(db, project):
    _expense(db)
    client = uploader(db, "rmk-2")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.cell(row=2, column=len(wbk._EXPENSE_HEADERS), value="客户确认可报")
    buf = io.BytesIO()
    wb.save(buf)
    resp = _upload(client, project, buf.getvalue())
    assert resp.status_code == 200, resp.text
    assert resp.json()["expense_updates"] == 1
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().one().remark == "客户确认可报"


def test_existing_remark_is_exported_back(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.remark = "上一轮写的备注"
    db.commit()
    wb = load_workbook(io.BytesIO(_download(uploader(db, "rmk-3"), project)))
    ws = wb[wbk.SHEET_EXPENSE]
    assert ws.cell(row=2, column=len(wbk._EXPENSE_HEADERS)).value == "上一轮写的备注"


def test_remark_only_edit_does_not_touch_amounts(db, project):
    """只改备注不填金额也是合法回填：金额三列一个都不能动。"""
    _expense(db, ex_tax="100.00")
    client = uploader(db, "rmk-4")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_EXPENSE]
    ws.cell(row=2, column=8).value = None                      # 未税留空
    ws.cell(row=2, column=len(wbk._EXPENSE_HEADERS), value="只改备注")
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, project, buf.getvalue()).status_code == 200
    db.expire_all()
    expense = db.execute(select(FProjectExpense)).scalars().one()
    assert expense.remark == "只改备注"
    assert expense.amount_ex_tax == Decimal("100.00")
    assert expense.amount_inc_tax == Decimal("113.00")


def test_clearing_remark_writes_null(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.remark = "待清空"
    db.commit()
    client = uploader(db, "rmk-5")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    wb[wbk.SHEET_EXPENSE].cell(row=2, column=len(wbk._EXPENSE_HEADERS)).value = None
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, project, buf.getvalue()).status_code == 200
    db.expire_all()
    assert db.execute(select(FProjectExpense)).scalars().one().remark is None


def test_unchanged_remark_is_not_a_write(db, project):
    _expense(db)
    expense = db.execute(select(FProjectExpense)).scalars().one()
    expense.remark = "没动过"
    db.commit()
    client = uploader(db, "rmk-6")
    content = _download(client, project)
    assert _upload(client, project, content).json()["expense_updates"] == 0


# ---------- D-16：05 表 UPDATE 走单调性守卫 + 事实审计（契约测试） ----------

def _seed_confirmed_snapshots(db, project, *months_amounts):
    contract = db.execute(select(MaintenanceProjectContract)).scalars().one()
    for month, amount in months_amounts:
        db.add(MaintenanceCollectionSnapshot(
            collection_id=str(uuid.uuid4()), project_id=project.project_id,
            project_contract_id=contract.project_contract_id,
            report_month=month, cumulative_amount=Decimal(amount),
            status="confirmed", source="legacy", version=1))
    db.commit()


_KEEP = object()


def _update_month(client, project, month_text: str, amount, *, remark=_KEEP):
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    for row in range(2, ws.max_row + 1):
        if ws.cell(row=row, column=3).value == month_text:
            ws.cell(row=row, column=1, value="UPDATE")
            ws.cell(row=row, column=4, value=amount)
            if remark is not _KEEP:
                ws.cell(row=row, column=7, value=remark)
            break
    else:
        raise AssertionError(f"下载的 05 表里没有 {month_text}")
    buf = io.BytesIO()
    wb.save(buf)
    return _upload(client, project, buf.getvalue())


def test_moved_collection_receipt_and_remark_columns_map_by_name(db, project):
    _seed_confirmed_snapshots(db, project, (date(2026, 7, 1), "10000.00"))
    snapshot = db.execute(select(MaintenanceCollectionSnapshot)).scalar_one()
    snapshot.receipt_reference = "REC-1"
    snapshot.remark = "NOTE-1"
    db.commit()
    client = uploader(db, "moved-collection")
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    for row in range(2, ws.max_row + 1):
        if ws.cell(row=row, column=3).value == "2026-07":
            left = ws.cell(row=row, column=5).value
            right = ws.cell(row=row, column=7).value
            ws.cell(row=row, column=5, value=right)
            ws.cell(row=row, column=7, value=left)
            break
    else:
        raise AssertionError("下载的 05 表里没有 2026-07")
    # 表头也随数据一起交换，模拟用户在 Excel 里整列移动
    left = ws.cell(row=1, column=5).value
    right = ws.cell(row=1, column=7).value
    ws.cell(row=1, column=5, value=right)
    ws.cell(row=1, column=7, value=left)
    buffer = io.BytesIO()
    wb.save(buffer)
    response = _upload(client, project, buffer.getvalue())
    assert response.status_code == 200, response.text
    db.expire_all()
    snapshot = db.execute(select(MaintenanceCollectionSnapshot)).scalar_one()
    assert snapshot.receipt_reference == "REC-1"
    assert snapshot.remark == "NOTE-1"


def test_excel_update_regressing_below_earlier_confirmed_month_is_rejected(db, project):
    """Excel 一格填错不能让已确认累计回款倒退：与直连接口同一条守卫、同一句文案。"""
    _seed_confirmed_snapshots(
        db, project, (date(2026, 6, 1), "10000.00"), (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _update_month(client, project, "2026-07", 5000)

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "collection_not_monotonic"
    assert "已确认累计回款不得低于更早月份的已确认累计回款" in detail["message"]
    db.expire_all()
    july = db.execute(select(MaintenanceCollectionSnapshot).where(
        MaintenanceCollectionSnapshot.report_month == date(2026, 7, 1))).scalar_one()
    assert july.cumulative_amount == Decimal("20000.00") and july.version == 1
    assert db.execute(select(MaintenanceProjectOperationAudit)).scalars().all() == []


def test_excel_update_leaves_fact_audit_naming_the_workbook_batch(db, project):
    _seed_confirmed_snapshots(
        db, project, (date(2026, 6, 1), "10000.00"), (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _update_month(client, project, "2026-07", 25000)

    assert resp.status_code == 200, resp.text
    batch_id = resp.json()["import_batch_id"]
    db.expire_all()
    july = db.execute(select(MaintenanceCollectionSnapshot).where(
        MaintenanceCollectionSnapshot.report_month == date(2026, 7, 1))).scalar_one()
    assert july.cumulative_amount == Decimal("25000.00")
    assert july.version == 2 and july.import_batch_id == batch_id
    audit = db.execute(select(MaintenanceProjectOperationAudit).where(
        MaintenanceProjectOperationAudit.entity_type == "collection",
        MaintenanceProjectOperationAudit.action == "update",
    )).scalars().one()
    assert audit.entity_id == july.collection_id
    assert audit.before_json["cumulative_amount"] == "20000.00"
    assert audit.after_json["cumulative_amount"] == "25000.00"
    assert audit.after_json["import_batch_id"] == batch_id
    # 批次号是上传请求标识而非 sys_import_batch.id，reason 不再冒充 import_batch_id
    assert f"上传请求 {batch_id}" in audit.reason
    assert "20000.00→25000.00" in audit.reason
    assert audit.operated_by == "wbk-uploader"


# ---------- 05 表终态单调守卫 + 新增/作废审计 + 无变化不计版本（契约测试） ----------

def _send_rows(client, project, rows, *, contract_no="HT-001", action="apply"):
    """从下载模板出发，从第 2 行起整行写 (操作, 报告月份, 累计金额[, 状态])。

    下载只带每份合同**最新**一条确认快照，多月份操作必须自己把行写全；
    状态列留空 = 沿用原状态（新月份默认 confirmed）。
    """
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    for offset, (operation, month_text, amount, *status) in enumerate(rows):
        row = 2 + offset
        ws.cell(row=row, column=1, value=operation)
        ws.cell(row=row, column=2, value=contract_no)
        ws.cell(row=row, column=3, value=month_text)
        ws.cell(row=row, column=4, value=amount)
        ws.cell(row=row, column=5, value=None)
        ws.cell(row=row, column=6, value=status[0] if status else None)
        ws.cell(row=row, column=7, value=None)
    buf = io.BytesIO()
    wb.save(buf)
    return _upload(client, project, buf.getvalue(), action=action)


def _month_row(db, month: date) -> MaintenanceCollectionSnapshot:
    return db.execute(select(MaintenanceCollectionSnapshot).where(
        MaintenanceCollectionSnapshot.report_month == month)).scalar_one()


def _collection_audits(db, action: str | None = None):
    statement = select(MaintenanceProjectOperationAudit).where(
        MaintenanceProjectOperationAudit.entity_type == "collection")
    if action is not None:
        statement = statement.where(MaintenanceProjectOperationAudit.action == action)
    return db.execute(statement.order_by(MaintenanceProjectOperationAudit.id)).scalars().all()


def test_excel_create_on_existing_month_below_earlier_confirmed_month_is_rejected(db, project):
    """「上传即覆盖」的 CREATE 命中既有月份 = 更新，同样过守卫，整本零写入。"""
    _seed_confirmed_snapshots(
        db, project, (date(2026, 6, 1), "10000.00"), (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _send_rows(client, project, [("CREATE", "2026-07", 5000)])

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "collection_not_monotonic"
    assert "HT-001 2026-07" in detail["message"]
    assert "已确认累计回款不得低于更早月份的已确认累计回款" in detail["message"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert july.cumulative_amount == Decimal("20000.00") and july.version == 1
    assert db.execute(select(MaintenanceProjectOperationAudit)).scalars().all() == []


def test_excel_multi_month_raise_is_judged_on_the_end_state(db, project):
    """红线：逐行守卫拿写了一半的序列比对，1 月 100→400 撞上还没改的 2 月=200 就整本拒。

    合法的整体抬高（1 月 100→400、2 月 200→500、3 月 300→600）终态单调，
    必须放行，且三行各落一条 update 审计。
    """
    _seed_confirmed_snapshots(
        db, project,
        (date(2026, 1, 1), "100.00"), (date(2026, 2, 1), "200.00"), (date(2026, 3, 1), "300.00"))
    client = uploader(db)

    resp = _send_rows(client, project, [
        ("UPDATE", "2026-01", 400), ("UPDATE", "2026-02", 500), ("UPDATE", "2026-03", 600)])

    assert resp.status_code == 200, resp.text
    assert resp.json()["collection_updates"] == 3
    batch_id = resp.json()["import_batch_id"]
    db.expire_all()
    for month, amount in ((1, "400.00"), (2, "500.00"), (3, "600.00")):
        row = _month_row(db, date(2026, month, 1))
        assert row.cumulative_amount == Decimal(amount) and row.version == 2
        assert row.import_batch_id == batch_id
    audits = _collection_audits(db, "update")
    assert len(audits) == 3
    assert {a.entity_id for a in audits} == {
        _month_row(db, date(2026, m, 1)).collection_id for m in (1, 2, 3)}
    assert all(f"上传请求 {batch_id}" in a.reason for a in audits)


def test_excel_fresh_create_below_earlier_confirmed_month_is_rejected(db, project):
    """红线：新月份的 CREATE 以前完全绕过守卫（6 月 1 万、7 月 2 万，追加 8 月 5 千也收）。"""
    _seed_confirmed_snapshots(
        db, project, (date(2026, 6, 1), "10000.00"), (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _send_rows(client, project, [("CREATE", "2026-08", 5000)])

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "collection_not_monotonic"
    assert "HT-001 2026-08" in detail["message"]
    assert "已确认累计回款不得低于更早月份的已确认累计回款" in detail["message"]
    assert detail["issues"] == [{
        "contract_no": "HT-001", "report_month": "2026-08",
        "code": "collection_not_monotonic", "message": detail["message"]}]
    db.expire_all()
    months = sorted(db.scalars(select(MaintenanceCollectionSnapshot.report_month)).all())
    assert months == [date(2026, 6, 1), date(2026, 7, 1)]        # 8 月没有落行
    assert db.execute(select(MaintenanceProjectOperationAudit)).scalars().all() == []


def test_excel_fresh_create_leaves_create_fact_audit(db, project):
    """红线：新月份 CREATE 以前不落事实审计——与直连 create_collection 同口径留痕。"""
    _seed_confirmed_snapshots(db, project, (date(2026, 6, 1), "10000.00"))
    client = uploader(db)

    resp = _send_rows(client, project, [("CREATE", "2026-07", 25000)])

    assert resp.status_code == 200, resp.text
    batch_id = resp.json()["import_batch_id"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    (audit,) = _collection_audits(db, "create")
    assert audit.entity_id == july.collection_id
    assert audit.before_json is None
    assert audit.after_json["cumulative_amount"] == "25000.00"
    assert audit.after_json["import_batch_id"] == batch_id
    assert "回传新增" in audit.reason and f"上传请求 {batch_id}" in audit.reason
    assert "HT-001 2026-07" in audit.reason
    assert audit.operated_by == "wbk-uploader"


def test_excel_void_leaves_fact_audit_naming_the_upload(db, project):
    """红线：D-01 删行=作废也是经营事实变更，以前只改状态不留痕。"""
    _seed_confirmed_snapshots(db, project, (date(2026, 6, 1), "10000.00"))
    client = uploader(db)
    wb = load_workbook(io.BytesIO(_download(client, project)))
    ws = wb[wbk.SHEET_COLLECTION]
    assert ws.cell(row=2, column=3).value == "2026-06"
    ws.cell(row=2, column=1, value="VOID")
    buf = io.BytesIO()
    wb.save(buf)

    resp = _upload(client, project, buf.getvalue())

    assert resp.status_code == 200, resp.text
    batch_id = resp.json()["import_batch_id"]
    db.expire_all()
    june = _month_row(db, date(2026, 6, 1))
    assert june.status == "void" and june.version == 2
    (audit,) = _collection_audits(db)
    assert audit.action == "void" and audit.entity_id == june.collection_id
    assert audit.before_json["status"] == "confirmed"
    assert audit.after_json["status"] == "void" and audit.after_json["version"] == 2
    assert "回传作废" in audit.reason and f"上传请求 {batch_id}" in audit.reason
    assert "HT-001 2026-06" in audit.reason


def test_excel_unchanged_update_is_not_a_new_version(db, project):
    """红线：原样回传一行以前也 version+1 并落一条「累计 X→X」的假审计。"""
    _seed_confirmed_snapshots(db, project, (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _update_month(client, project, "2026-07", 20000)

    assert resp.status_code == 200, resp.text
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert july.version == 1 and july.cumulative_amount == Decimal("20000.00")
    # 没改就不算本次上传写的：来源/批次保持原写入者
    assert july.source == "legacy" and july.import_batch_id is None
    assert _collection_audits(db) == []


def test_excel_remark_only_update_names_the_remark_in_the_reason(db, project):
    """红线：只改备注时 reason 以前仍写「累计 20000.00→20000.00」，把没变的说成变了。"""
    _seed_confirmed_snapshots(db, project, (date(2026, 7, 1), "20000.00"))
    client = uploader(db)

    resp = _update_month(client, project, "2026-07", 20000, remark="补充说明")

    assert resp.status_code == 200, resp.text
    batch_id = resp.json()["import_batch_id"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert july.remark == "补充说明" and july.version == 2
    (audit,) = _collection_audits(db, "update")
    assert audit.before_json["remark"] is None
    assert audit.after_json["remark"] == "补充说明"
    assert "备注 空→补充说明" in audit.reason
    assert "累计" not in audit.reason and f"上传请求 {batch_id}" in audit.reason


def test_excel_every_regressing_month_is_listed_in_issues(db, project):
    """红线：多行倒退以前只报第一行（且 apply 的 422 不带 issues）——D-02 行级回执。"""
    _seed_confirmed_snapshots(
        db, project,
        (date(2026, 6, 1), "10000.00"), (date(2026, 7, 1), "20000.00"), (date(2026, 8, 1), "30000.00"))
    client = uploader(db)

    resp = _send_rows(client, project, [("UPDATE", "2026-07", 5000), ("UPDATE", "2026-08", 6000)])

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "collection_not_monotonic"
    assert "另有 1 行" in detail["message"]
    assert [issue["report_month"] for issue in detail["issues"]] == ["2026-07", "2026-08"]
    assert all(issue["code"] == "collection_not_monotonic" for issue in detail["issues"])
    assert all("不得低于更早月份" in issue["message"] for issue in detail["issues"])
    db.expire_all()
    assert _month_row(db, date(2026, 7, 1)).cumulative_amount == Decimal("20000.00")
    assert _month_row(db, date(2026, 8, 1)).cumulative_amount == Decimal("30000.00")
    assert {row.version for row in db.scalars(select(MaintenanceCollectionSnapshot))} == {1}
    assert db.execute(select(MaintenanceProjectOperationAudit)).scalars().all() == []


# ---------- 05 表作废优先 / 状态列校验 / 共享写路径形状守卫（D-02、D-16 复核 #7） ----------

def _seed_snapshot(db, project, month: date, amount, *, status="confirmed",
                   voided_by: str | None = None) -> MaintenanceCollectionSnapshot:
    """种一条快照；``voided_by`` 给了就同时落一条 void 事实审计（面板作废留痕）。"""
    contract = db.execute(select(MaintenanceProjectContract)).scalars().one()
    row = MaintenanceCollectionSnapshot(
        collection_id=str(uuid.uuid4()), project_id=project.project_id,
        project_contract_id=contract.project_contract_id,
        report_month=month, cumulative_amount=Decimal(amount),
        status=status, source="legacy", version=1)
    db.add(row)
    if voided_by is not None:
        operations._fact_audit(
            db, project_id=project.project_id, entity_type="collection",
            entity_id=row.collection_id, action="void",
            before={"status": "confirmed"}, after={"status": "void"},
            reason="面板作废", operated_by=voided_by)
    db.commit()
    return row


def test_excel_create_on_voided_month_is_a_row_receipt_and_the_rest_still_applies(db, project):
    """红线：D-02 作废优先。05 表导出只带 confirmed 行，上传者看不到 7 月已作废；
    以前 CREATE 7 月直接把作废月复活成 confirmed（审计写「状态 void→confirmed」）。
    现在该行不写、回执点名作废人与时间，同一文件里 6 月的改动照常生效（行级，不整本拒）。"""
    _seed_snapshot(db, project, date(2026, 6, 1), "10000.00")
    july = _seed_snapshot(db, project, date(2026, 7, 1), "20000.00",
                          status="void", voided_by="张三")
    client = uploader(db)

    resp = _send_rows(client, project, [
        ("CREATE", "2026-07", 15000),
        ("UPDATE", "2026-06", 12000),
    ])

    assert resp.status_code == 200, resp.text
    body = resp.json()
    (receipt,) = body["voided_rows"]
    assert receipt["code"] == "collection_voided"
    assert receipt["contract_no"] == "HT-001" and receipt["report_month"] == "2026-07"
    assert receipt["entity_id"] == july.collection_id
    assert receipt["voided_by"] == "张三" and receipt["voided_at"]
    assert receipt["sheet"] == wbk.SHEET_COLLECTION and receipt["reason"] == "row_voided"
    assert "已被 张三 于 " in receipt["message"] and "修改未生效" in receipt["message"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert (july.status, july.cumulative_amount, july.version) == ("void", Decimal("20000.00"), 1)
    june = _month_row(db, date(2026, 6, 1))
    assert (june.cumulative_amount, june.version) == (Decimal("12000.00"), 2)
    # 7 月没有任何新审计：只有种数据时的那条 void；6 月一条 update
    assert [(a.action, a.entity_id) for a in _collection_audits(db)] == [
        ("void", july.collection_id), ("update", june.collection_id)]


@pytest.mark.parametrize("row", [
    ("UPDATE", "2026-07", 20000, "confirmed"),
    ("CREATE", "2026-07", 25000, "confirmed"),
    ("UPDATE", "2026-07", 20000, "unconfirmed"),
])
def test_excel_explicit_status_cannot_revive_a_voided_month(db, project, row):
    """状态列写 confirmed/unconfirmed 也不复活：作废优先是绝对的，复活不走 Excel。
    没有作废审计（D-16 之前作废的旧数据）时回执不点名，但同样不写。"""
    _seed_snapshot(db, project, date(2026, 6, 1), "10000.00")
    _seed_snapshot(db, project, date(2026, 7, 1), "20000.00", status="void")
    client = uploader(db)

    resp = _send_rows(client, project, [row])

    assert resp.status_code == 200, resp.text
    (receipt,) = resp.json()["voided_rows"]
    assert receipt["code"] == "collection_voided" and receipt["voided_by"] is None
    assert "该行已被作废，修改未生效" in receipt["message"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert (july.status, july.cumulative_amount, july.version) == ("void", Decimal("20000.00"), 1)
    assert _collection_audits(db) == []


def test_excel_blank_status_does_not_confirm_an_unconfirmed_month(db, project):
    """红线：CREATE 命中既有 unconfirmed 月份、状态留空，以前默认成 confirmed——
    空格子把「未确认」翻成「已确认」。留空 = 沿用原状态，确认必须显式写。"""
    _seed_snapshot(db, project, date(2026, 7, 1), "5000.00", status="unconfirmed")
    client = uploader(db)

    resp = _send_rows(client, project, [("CREATE", "2026-07", 6000)])

    assert resp.status_code == 200, resp.text
    assert resp.json()["voided_rows"] == []
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert (july.status, july.cumulative_amount, july.version) == ("unconfirmed", Decimal("6000.00"), 2)
    (audit,) = _collection_audits(db, "update")
    assert "累计 5000.00→6000.00" in audit.reason and "状态" not in audit.reason


def test_excel_explicit_confirmed_status_still_confirms_an_unconfirmed_month(db, project):
    _seed_snapshot(db, project, date(2026, 7, 1), "5000.00", status="unconfirmed")
    client = uploader(db)

    resp = _send_rows(client, project, [("UPDATE", "2026-07", 5000, "confirmed")])

    assert resp.status_code == 200, resp.text
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert (july.status, july.version) == ("confirmed", 2)
    (audit,) = _collection_audits(db, "update")
    assert "状态 unconfirmed→confirmed" in audit.reason


@pytest.mark.parametrize("action", ["validate", "apply"])
def test_excel_free_text_status_is_a_422_with_the_row_number(db, project, action):
    """红线：状态列自由文本（「已确认」）以前 validate 说合法、apply 在终态 flush 撞
    CHECK 约束变成 500 且无回执；直连接口对同样输入是 422。"""
    _seed_snapshot(db, project, date(2026, 7, 1), "20000.00")
    client = uploader(db)

    resp = _send_rows(client, project, [("UPDATE", "2026-07", 25000, "已确认")], action=action)

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_status"
    assert "第 2 行" in detail["message"] and "confirmed、unconfirmed 或 void" in detail["message"]
    db.expire_all()
    july = _month_row(db, date(2026, 7, 1))
    assert (july.cumulative_amount, july.version) == (Decimal("20000.00"), 1)
    assert _collection_audits(db) == []


def _op(contract, month: date, amount, *, operation="CREATE", status=None) -> wbk.CollectionOp:
    return wbk.CollectionOp(
        operation=operation, project_contract_id=contract.project_contract_id,
        contract_no=contract.contract_no, report_month=month,
        cumulative_amount=Decimal(amount), receipt_reference=None, remark=None,
        collection_status=status)


def test_shared_apply_rejects_duplicate_month_ops_before_any_write(db, project):
    """红线：共享写路径不判重。独立解析器会拦同合同同月重复行，V2 解析器不会——
    两条新行都 add 进 session（不自动 flush，第二条查不到第一条），终态 flush 撞唯一
    约束成 500。这里直接喂计划，证明守卫在共享路径而不靠解析器补丁。"""
    _seed_snapshot(db, project, date(2026, 6, 1), "10000.00")
    contract = db.execute(select(MaintenanceProjectContract)).scalars().one()
    plan = wbk.WorkbookPlan(project.project_id, (), (
        _op(contract, date(2026, 8, 1), "30000.00"),
        _op(contract, date(2026, 8, 1), "35000.00"),
    ))

    with pytest.raises(wbk.WorkbookError) as raised:
        wbk.apply(db, plan, operated_by="wbk-uploader", import_batch_id=str(uuid.uuid4()))

    assert raised.value.code == "duplicate_month"
    assert raised.value.issues == [{
        "contract_no": "HT-001", "report_month": "2026-08", "code": "duplicate_month",
        "message": raised.value.message}]
    assert "只能有一条累计快照" in raised.value.message
    db.rollback()
    db.expire_all()
    assert sorted(db.scalars(select(MaintenanceCollectionSnapshot.report_month))) == [date(2026, 6, 1)]
    assert _collection_audits(db) == []


def test_shared_apply_rejects_free_text_status_before_any_write(db, project):
    """V2 解析器不校验状态列；共享路径在加锁 / 写入之前就拒成 422（行级 issues）。"""
    _seed_snapshot(db, project, date(2026, 6, 1), "10000.00")
    contract = db.execute(select(MaintenanceProjectContract)).scalars().one()
    plan = wbk.WorkbookPlan(project.project_id, (), (
        _op(contract, date(2026, 7, 1), "20000.00", status="已确认"),
    ))

    with pytest.raises(wbk.WorkbookError) as raised:
        wbk.apply(db, plan, operated_by="wbk-uploader", import_batch_id=str(uuid.uuid4()))

    assert raised.value.code == "invalid_status"
    assert [(i["report_month"], i["code"]) for i in raised.value.issues] == [("2026-07", "invalid_status")]
    db.rollback()
    db.expire_all()
    assert sorted(db.scalars(select(MaintenanceCollectionSnapshot.report_month))) == [date(2026, 6, 1)]
