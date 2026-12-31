"""D-0089 线上已装交接视图和独立主站都须保留实扣，零占用新行仅供追溯。"""

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models.system import SysUser
from app.services.maintenance_repair import active_deducted
from tests.test_maintenance_analytics import _part, _project
from tests.test_maintenance_project_foundation import _alembic_cfg
from tests.test_maintenance_return_metrics import _receipt
from tests.test_return_handoffs import _install_return_views, _list, _send


def _migrate(db, action):
    # Run the actual revision in this test's transaction, including any unified views.
    module = ScriptDirectory.from_config(_alembic_cfg()).get_revision("7ea3da9b041c").module
    with Operations.context(MigrationContext.configure(db.connection())):
        getattr(module, action)()


@pytest.mark.parametrize("unified", [False, True])
def test_upgrade_retains_reservations_without_charging_order_edits(db, unified):
    if unified:
        db.execute(text("CREATE SCHEMA unified"))
        _install_return_views(db)
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _migrate(db, "downgrade")
    row = _receipt(db, _project(db, "RET-BASELINE"), _part(db, "OLD-PN"), "6")
    row.return_type = "replaced"
    actor = SysUser(username="old-actor", password_hash="unused", role="readonly")
    db.add(actor)
    db.flush()
    db.execute(text("""
        INSERT INTO maintenance_repair_order (id, creator_id, mode, route, note)
        VALUES ('old', :actor, 'external', 'assigned', '')
    """), {"actor": actor.id})
    add_line = text("""
        INSERT INTO maintenance_repair_order_line
            (order_id, position, pn, description, qty, source_receipt_id, source_head_no, source_version)
        VALUES ('old', :position, :pn, '', :qty, :receipt, :head, :version)
    """)
    source = dict(pn=row.pn, receipt=row.rkd_line_id, head=row.head_no, version=row.version)
    db.execute(add_line, dict(source, position=0, qty=2))
    if unified:
        _send(db, row, 3)
    used = 5 if unified else 2
    assert active_deducted(db, row.rkd_line_id) == used
    db.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    _migrate(db, "upgrade")
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert active_deducted(db, row.rkd_line_id) == used
    assert db.scalar(text("SELECT source_reserved_qty FROM maintenance_repair_order_line")) == 2
    db.execute(text("UPDATE maintenance_repair_order_line SET qty=10"))
    db.execute(add_line, dict(source, position=1, qty=50))
    assert active_deducted(db, row.rkd_line_id) == used
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE maintenance_repair_order_line SET source_reserved_qty=3 WHERE position=0"))
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE maintenance_rkd_return_line SET qty=1 WHERE rkd_line_id=:id"),
                   {"id": row.rkd_line_id})
    if unified:
        assert _list(db, row)["available_qty"] == 1
        _install_return_views(db)
        assert _list(db, row)["available_qty"] == 1
        assert active_deducted(db, row.rkd_line_id) == used
    # Existing readers must never reinterpret 60 reference units as real reservations.
    with pytest.raises(DBAPIError, match="refusing repair"), db.begin_nested():
        _migrate(db, "downgrade")
    assert active_deducted(db, row.rkd_line_id) == used


def test_reference_alone_permits_source_correction_but_does_not_enable_a_downgrade(db):
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    row = _receipt(db, _project(db, "RET-REF"), _part(db, "REFERENCE-PN"), "2")
    actor = SysUser(username="manager", password_hash="unused", role="readonly")
    db.add(actor)
    db.flush()
    insert = text("""
        INSERT INTO maintenance_repair_order (id, creator_id, mode, route, manager_id, note)
        VALUES ('new', :actor, :mode, 'managed', :actor, '')
    """)
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(insert, {"actor": actor.id, "mode": "external"})
    db.execute(insert, {"actor": actor.id, "mode": "internal"})
    with pytest.raises(DBAPIError, match="refusing repair"), db.begin_nested():
        _migrate(db, "downgrade")
    db.execute(text("""
        INSERT INTO maintenance_repair_order_line
            (order_id, position, pn, description, qty, source_receipt_id, source_head_no, source_version)
        VALUES ('new', 0, :pn, '', 7, :receipt, :head, :version)
    """), dict(pn=row.pn, receipt=row.rkd_line_id, head=row.head_no, version=row.version))
    row.qty = 1
    row.test_result = "好品"
    db.flush()
    assert active_deducted(db, row.rkd_line_id) == 0
