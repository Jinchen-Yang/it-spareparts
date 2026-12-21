"""Durable source manifests and expiring worker claims for batch uploads."""
from alembic import op
import sqlalchemy as sa

revision = "1d9b6fa08c42"
down_revision = "ab73d15c804e"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sys_import_job", sa.Column("lease_token", sa.String(32)))
    op.add_column("sys_import_job", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.create_index("ix_import_job_processing", "sys_import_job", ["id"],
                    postgresql_where=sa.text("status = 'processing'"))
    op.create_table(
        "sys_import_job_file",
        sa.Column("job_id", sa.Integer, sa.ForeignKey("sys_import_job.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer, primary_key=True),
        sa.Column("filename", sa.String(256), nullable=False),
        sa.Column("file_hash", sa.String(64), nullable=False),
        sa.Column("expected_void_fingerprint", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("batch_id", sa.Integer, sa.ForeignKey("sys_import_batch.id", ondelete="SET NULL")),
        sa.Column("note", sa.Text),
        sa.CheckConstraint("position > 0", name="ck_import_job_file_position"),
        sa.CheckConstraint("status IN ('pending','processing','done','failed')", name="ck_import_job_file_status"),
    )


def downgrade():
    # Producers write the job before its manifest. Wait in the same order and
    # keep both locks until commit so no new manifest can pass the check.
    op.execute("LOCK TABLE sys_import_job, sys_import_job_file IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS (SELECT FROM sys_import_job_file f JOIN sys_import_job j ON j.id=f.job_id
                       WHERE j.status='processing')
    """)):
        raise RuntimeError("请先完成进行中的批量导入作业，再回退迁移")
    op.drop_table("sys_import_job_file")
    op.drop_index("ix_import_job_processing", table_name="sys_import_job")
    op.drop_column("sys_import_job", "lease_until")
    op.drop_column("sys_import_job", "lease_token")
