"""WBDD confirmation must reject other protocols without locking their batches."""

from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceDemandTombstone,
)
from app.models.maintenance_project import MaintenanceProject, MaintenanceProjectAuditLog
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit,
    MaintenanceProjectWorkbookState,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.models.system import SysAuditLog, SysImportBatch
from app.services import maintenance_wbdd_sync as sync
from app.services.maintenance_wbdd_reconciliation import build_candidates
from tests.test_maintenance_wbdd_sync import prepared


def _business_state(db):
    models = (
        SysImportBatch, FMaintenanceOrder, FMaintenanceLine,
        MaintenanceSourceOrderAssignment, MaintenanceDemandTombstone,
        MaintenanceProject, MaintenanceProjectAuditLog,
        MaintenanceProjectWorkbookState, MaintenanceProjectOperationAudit,
        MaintenanceSiteIssue, MaintenanceSiteIssueLine, SysAuditLog,
    )
    return {
        model.__tablename__: db.execute(
            select(*model.__table__.columns).order_by(*model.__table__.primary_key.columns)
        ).all()
        for model in models
    }


@pytest.mark.parametrize(
    "file_type,status",
    [("maint_bulk", "processing"), ("maint_bulk", "success"), ("sales", "success")],
)
def test_wbdd_rejects_locked_batch_of_another_protocol_without_waiting(db, file_type, status):
    project, _part, parent, _first, _second, upload = prepared(db)
    candidates = build_candidates(db, upload, allowed_project_ids={project.project_id})
    assert candidates["readiness"] == "ready"
    assert parent.raw_order_id in {
        item["source_order_id"] for item in candidates["missing_orders"]
    }
    wrong_batch = SysImportBatch(
        filename="another-protocol.xlsx", file_type=file_type,
        file_hash=uuid4().hex, status=status, report_json=dict(upload.report_json),
    )
    db.add(wrong_batch)
    db.flush()
    batch_id, source_id, project_id = wrong_batch.id, parent.raw_order_id, project.project_id
    digest = candidates["candidate_digest"]
    db.commit()
    before = _business_state(db)
    db.commit()

    # Reproduce the hazardous order without a scheduler-dependent barrier:
    # another protocol already owns this batch row; WBDD takes its real global
    # lock and must reject the type without waiting for that unrelated row.
    with SessionLocal() as holder, SessionLocal() as caller:
        assert holder.scalar(
            select(SysImportBatch.id).where(SysImportBatch.id == batch_id).with_for_update()
        ) == batch_id
        caller.execute(text("SET LOCAL lock_timeout = '750ms'"))
        caller.execute(text("SET LOCAL statement_timeout = '3s'"))
        with pytest.raises(sync.ReconciliationConflict, match="原件上传批次"):
            sync.apply_reconciliation(
                caller, batch_id=batch_id, expected_digest=digest,
                source_order_ids=[source_id], line_ids=[],
                reason="合成数据确认", operated_by="wbdd-lock-scope-test",
                allowed_project_ids={project_id}, idempotency_key=f"wrong-kind-{uuid4().hex}",
            )
        assert not caller.new and not caller.dirty and not caller.deleted
        assert _business_state(caller) == before

    db.expire_all()
    assert _business_state(db) == before
