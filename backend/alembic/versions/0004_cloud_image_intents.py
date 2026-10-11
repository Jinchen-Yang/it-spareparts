"""云端图片登记意图与 PN 文件编号；不读取或搬运 OSS 图片。"""

import sqlalchemy as sa
from alembic import op

revision = "0004_cloud_image_intents"
down_revision = "0003_images_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "pn", sa.Column("next_image_no", sa.Integer(), server_default="1", nullable=False)
    )
    op.add_column("image", sa.Column("file_no", sa.Integer(), nullable=True))
    op.add_column("image", sa.Column("filename", sa.String(255), nullable=True))
    op.add_column("image", sa.Column("original_filename", sa.String(255), nullable=True))
    # 旧对象保留原 key；只补充稳定显示编号，不在数据库迁移里访问 OSS。
    op.execute("""WITH numbered AS (
        SELECT id, ROW_NUMBER() OVER (PARTITION BY pn_id ORDER BY created_at,id) AS n FROM image
    ) UPDATE image SET file_no=numbered.n, original_filename=''
        FROM numbered WHERE image.id=numbered.id""")
    # 固定迁移算法，不导入未来可能变化的业务函数。UTF-8 按完整字符截到 180 字节。
    op.execute(r"""DO $migration$
    DECLARE item RECORD; safe TEXT; extension TEXT;
    BEGIN
        FOR item IN SELECT image.id, image.file_no, image.content_type, pn.pn_display
                    FROM image JOIN pn ON pn.id=image.pn_id LOOP
            safe := btrim(regexp_replace(item.pn_display,
                $invalid$[\\/:*?"<>|[:cntrl:]]$invalid$, '_', 'g'), ' .');
            WHILE octet_length(safe) > 180 LOOP
                safe := left(safe, char_length(safe)-1);
            END LOOP;
            IF safe = '' THEN safe := 'PN'; END IF;
            extension := CASE item.content_type WHEN 'image/jpeg' THEN 'jpg'
                WHEN 'image/png' THEN 'png' ELSE 'webp' END;
            UPDATE image SET filename=safe || '_' || item.file_no || '.' || extension
                WHERE id=item.id;
        END LOOP;
    END $migration$;""")
    op.execute("""UPDATE pn SET next_image_no = counts.n + 1 FROM
        (SELECT pn_id,MAX(file_no) AS n FROM image GROUP BY pn_id) counts
        WHERE pn.id=counts.pn_id""")
    for name in ("file_no", "filename", "original_filename"):
        op.alter_column("image", name, nullable=False)
    op.create_unique_constraint("uq_image_pn_file_no", "image", ["pn_id", "file_no"])
    op.create_check_constraint(op.f("ck_image_file_no"), "image", "file_no > 0")
    op.drop_constraint(op.f("ck_image_status"), "image", type_="check")
    op.create_check_constraint(
        op.f("ck_image_status"), "image", "status IN ('processing','gallery','candidate','deleted')"
    )
    op.add_column("upload_session", sa.Column("target_pn_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_upload_session_target_pn_id_pn"), "upload_session", "pn", ["target_pn_id"], ["id"]
    )
    op.create_table(
        "upload_intent",
        sa.Column("upload_id", sa.Uuid(), primary_key=True),
        sa.Column("image_id", sa.Uuid(), nullable=False),
        sa.Column("source_etag", sa.String(256), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.CheckConstraint("status IN ('prepared','done')", name=op.f("ck_upload_intent_status")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_upload_intent_attempts")),
        sa.ForeignKeyConstraint(["upload_id"], ["upload_session.id"]),
        sa.ForeignKeyConstraint(["image_id"], ["image.id"]),
    )
    op.create_index("ix_upload_intent_image_id", "upload_intent", ["image_id"])
    op.create_index("ix_upload_intent_status", "upload_intent", ["status"])


def downgrade():
    # processing 图片是尚未发布的技术状态；降级前须先完成或人工处理意图。
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT COUNT(*) FROM image WHERE status='processing'")):
        raise RuntimeError("仍有云端图片登记未完成，不能降级")
    op.drop_table("upload_intent")
    op.drop_column("upload_session", "target_pn_id")
    op.drop_constraint(op.f("ck_image_status"), "image", type_="check")
    op.create_check_constraint(
        op.f("ck_image_status"), "image", "status IN ('gallery','candidate','deleted')"
    )
    op.drop_constraint("uq_image_pn_file_no", "image", type_="unique")
    op.drop_constraint(op.f("ck_image_file_no"), "image", type_="check")
    for name in ("original_filename", "filename", "file_no"):
        op.drop_column("image", name)
    op.drop_column("pn", "next_image_no")
