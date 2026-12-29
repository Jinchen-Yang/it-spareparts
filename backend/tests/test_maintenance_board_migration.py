"""D-0087 项目墙触发器及目录索引升级、降级与模型一致性。"""

from sqlalchemy import text

from app.db import engine
from tests.boss_board_helpers import insert_import_batch, make_project


def test_browse_indexes_cover_both_sides_and_only_new_revision(db):
    from alembic import command
    from tests.test_maintenance_project_foundation import _alembic_cfg

    def indexes():
        with engine.begin() as tx:
            return {name: definition for name, definition in tx.execute(text("""
                SELECT indexname, indexdef FROM pg_indexes
                WHERE schemaname='public' AND tablename='dim_part'
            """))}

    current = indexes()
    additions = {f"ix_part_{col}_trgm": col for col in ("pn_std", "description")}
    for name, col in additions.items():
        assert f"USING gin ({col} gin_trgm_ops)" in current.get(name, "")
    db.commit()
    cfg = _alembic_cfg()
    try:
        command.downgrade(cfg, "b871eb9298d3")
        assert indexes() == {k: v for k, v in current.items() if k not in additions}
    finally:
        command.upgrade(cfg, "head")
    assert indexes() == current
    command.check(cfg)


def test_source_triggers_cover_non_orm_writes_and_can_be_downgraded(db):
    from alembic import command

    from tests.test_maintenance_project_foundation import _alembic_cfg

    project = make_project(db).project_id
    sources = {
        "maintenance_project", "maintenance_project_contract", "maintenance_rkd_return_line",
        "maintenance_collection_snapshot", "maintenance_project_expense_attribution",
        "f_maintenance_order", "f_maintenance_line", "maintenance_manual_cost_override",
        "maintenance_source_order_assignment", "maintenance_demand_tombstone", "f_sales_order",
        "maintenance_ckd_head_row", "maintenance_ckd_line_row", "maintenance_ckd_import_batch",
        "maintenance_doc_head_row", "maintenance_doc_line_row", "maintenance_doc_import_batch",
        "maintenance_site_issue", "maintenance_site_issue_line", "maintenance_return_obligation",
        "product_categories", "dim_part", "sys_import_batch", "maintenance_project_alias",
        "maintenance_project_user_assignment", "sys_user", "part_alias", "part_pool",
        "part_pool_member", "maintenance_wbdd_import_receipt",
        "maintenance_demand_delete_intent_item",
    }
    triggers = text("""
        SELECT c.relname, bit_or(t.tgtype::int)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE t.tgname LIKE 'maintenance_board_%' AND t.tgenabled='O'
        GROUP BY c.relname
    """)
    for name, mask in db.execute(triggers):
        if mask & (4 | 8 | 16 | 32) == (4 | 8 | 16 | 32):
            sources.discard(name)
    assert not sources
    db.commit()
    cfg = _alembic_cfg()
    try:
        command.downgrade(cfg, "c54a04bb4419")
        with engine.begin() as tx:
            assert not tx.execute(triggers).all()
            assert tx.scalar(text("SELECT project_id FROM maintenance_project")) == project
            assert tx.scalar(text("SELECT to_regclass('maintenance_board_snapshot')")) is None
    finally:
        command.upgrade(cfg, "head")
    # 三张表都必须登记到模型里，避免下一次自动生成迁移时将其当作孤表删除。
    command.check(cfg)
    insert_import_batch(db, "maint_bulk", "processing")
    assert db.scalar(text("SELECT count(*) FROM maintenance_board_event")) == 0
    insert_import_batch(db, "sales", "success")
    assert db.scalar(text("SELECT scope FROM maintenance_board_event")) == "global"
