"""项目月度工作簿确认与项目备注修改共用根事务内的版本记号。"""

from datetime import date

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceProjectWorkbookOperation,
    MaintenanceProjectWorkbookState,
)
from app.security import UserContext
from app.services import maintenance_project_catalog as catalog
from app.services import maintenance_workbook_state as workbook
from app.services.maintenance_project_workbook_adapter import MaintenanceProjectWorkbookAdapter
from app.services.maintenance_project_workbook_v2 import WorkbookValidation


@pytest.mark.parametrize("adapter_first", [True, False], ids=["adapter-first", "catalog-first"])
def test_monthly_confirmation_and_catalog_share_one_revision_per_transaction(db, adapter_first):
    project_id = "adapter-revision"
    operator = "adapter-test"
    db.add(MaintenanceProject(
        project_id=project_id, project_code=project_id,
        display_name=project_id, lifecycle_status="ongoing",
    ))
    db.commit()

    def edit_note():
        catalog.update_project(
            db, project_id=project_id, version=1, updates={"project_note": "updated"},
            reason="工作簿同事务回归", operated_by=operator,
        )

    workbook.lock_workbook_states(db, project_ids=[project_id])
    root = db.get_transaction()
    if not adapter_first:
        edit_note()

    adapter = MaintenanceProjectWorkbookAdapter(
        db, user_ctx=UserContext(user_id=operator, role="admin", is_authenticated=True),
        operator=operator, as_of=date(2025, 1, 1),
    )
    # 模拟零新增回款的月度确认。校验计划必须匹配调用时的实际版本。
    plan = WorkbookValidation(
        validation_id="monthly-confirm", project_id=project_id, export_id="monthly-export",
        expected_revision=adapter.current_revision(project_id), file_sha256="a" * 64,
        creates=(), unchanged=True, metadata={},
    )
    adapter.apply_collections_atomically(plan, ())
    receipt = select(MaintenanceProjectWorkbookOperation.operation_key).where(
        MaintenanceProjectWorkbookOperation.project_id == project_id,
        MaintenanceProjectWorkbookOperation.operation_type == "file_apply",
    )
    # 同一事务已递增版本时仍须 flush 文件记录，直接查连接避免自动刷盘。
    expected_key = f"workbook-file:{plan.file_sha256}"
    assert db.connection().execute(receipt).scalar_one() == expected_key
    if adapter_first:
        edit_note()
    assert db.get_transaction() is root
    db.commit()

    with SessionLocal() as reader:
        assert reader.get(MaintenanceProject, project_id).project_note == "updated"
        assert reader.execute(receipt).scalar_one() == expected_key
        state = reader.get(MaintenanceProjectWorkbookState, project_id)
        assert state.revision == 1
        assert state.data_version == workbook._workbook_data_version(project_id, 1)

    workbook.bump_workbook_revision(db, project_id=project_id)
    db.commit()
    with SessionLocal() as reader:
        state = reader.get(MaintenanceProjectWorkbookState, project_id)
        assert state.revision == 2
        assert state.data_version == workbook._workbook_data_version(project_id, 2)
        assert reader.execute(receipt).scalar_one() == expected_key
