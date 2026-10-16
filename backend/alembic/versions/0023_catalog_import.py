"""D-36 目录导入：part 映射、冲突、水位与运行记录四张表。

只新增表和索引，不改任何旧列；升级前旧代码只是多看见几张无人读的表。
导入写出的 PN/SKU 是普通业务行，降级不删除，旧代码仍能列出这些商品，
丢掉的只是映射、水位和冲突报告，因此不像 0021 那样要求排空队列后才能回滚。
PR #59 先合并占用了 0022（采购价授权），本迁移顺延为 0023，保持单一 head。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0023_catalog_import"
down_revision = "0022_purchase_price_grant"
branch_labels = None
depends_on = None


def upgrade():
    # 本revision尚未上线；建带指向 pn 外键的表需短暂锁 pn，
    # 锁争用时回滚整个迁移，不无限等待生产写事务。
    op.execute("SET LOCAL lock_timeout='3s'")
    op.create_table(
        "catalog_part_link",
        sa.Column("source_namespace", sa.String(16), primary_key=True),
        sa.Column("part_id", sa.BigInteger(), primary_key=True),
        sa.Column("pn_id", sa.Uuid(), sa.ForeignKey("pn.id", name="fk_catalog_part_link_pn_id_pn")),
        sa.Column("pn_std", sa.String(256), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("merged_into_part_id", sa.BigInteger()),
        sa.Column("upstream_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active','merged')", name="status"),
    )
    op.create_index(
        "uq_catalog_part_link_pn_id",
        "catalog_part_link",
        ["pn_id"],
        unique=True,
        postgresql_where=sa.text("pn_id IS NOT NULL"),
    )
    op.create_index(
        "ix_catalog_part_link_target",
        "catalog_part_link",
        ["source_namespace", "merged_into_part_id"],
    )
    op.create_table(
        "catalog_import_conflict",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_namespace", sa.String(16), nullable=False),
        sa.Column("part_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "pn_id", sa.Uuid(), sa.ForeignKey("pn.id", name="fk_catalog_import_conflict_pn_id_pn")
        ),
        sa.Column("detail", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('open','resolved')", name="status"),
        sa.UniqueConstraint(
            "source_namespace", "part_id", "kind", name="uq_catalog_import_conflict_identity"
        ),
    )
    op.create_index(
        "ix_catalog_import_conflict_source_namespace",
        "catalog_import_conflict",
        ["source_namespace"],
    )
    op.create_index("ix_catalog_import_conflict_pn_id", "catalog_import_conflict", ["pn_id"])
    op.create_table(
        "catalog_import_state",
        sa.Column("source_namespace", sa.String(16), primary_key=True),
        sa.Column("cursor", sa.Text()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("full_pass_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_full_pass_completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_pn_itsp_snapshot_part",
        "pn",
        [sa.text("(itsp_snapshot->>'part_id')")],
        postgresql_where=sa.text("(itsp_snapshot->>'status') = 'exact'"),
    )
    op.create_table(
        "catalog_import_run",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_namespace", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bound_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unchanged_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tombstone_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deactivated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("conflict_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('running','completed','failed')", name="status"),
        sa.CheckConstraint("mode IN ('full','incremental')", name="mode"),
    )


def downgrade():
    # 建号产物是普通 PN/SKU 业务行，回滚只删这四张导入表，不动商品与库存。
    # 这四张表带指向 pn 的外键：删表要先锁 pn 排除并发写事务，
    # 否则会以引擎 5s 语句超时（57014）卡死在写事务上，而不是 0021 那样的快速拒绝。
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute("LOCK TABLE pn IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    op.drop_index("ix_pn_itsp_snapshot_part", table_name="pn")
    op.drop_table("catalog_import_run")
    op.drop_table("catalog_import_state")
    op.drop_table("catalog_import_conflict")
    op.drop_table("catalog_part_link")
