"""D-0076 机型内备件分组，原归属默认沿用主档自动分类。"""

import sqlalchemy as sa

from alembic import op

revision = "b52c7e1d90a4"
down_revision = "a71d23f6e4b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("machine_model_member", sa.Column("group_name", sa.String(64)))


def downgrade():
    # 检查和删列之间不允许并发分组，否则旧结构无法保留已经提交的选择。
    op.execute("LOCK TABLE machine_model_member IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM machine_model_member WHERE group_name IS NOT NULL) THEN
                RAISE EXCEPTION '机型备件仍有自定义分组，禁止有损降级';
            END IF;
        END $$;
    """)
    op.drop_column("machine_model_member", "group_name")
