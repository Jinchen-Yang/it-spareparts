"""D-0087 维保墙共享计算输入与同事务失效。PostgreSQL 15。"""

from alembic import op

revision = "b871eb9298d3"
down_revision = "c54a04bb4419"
branch_labels = None
depends_on = None

# 同号合同、挂靠、目录和来源健康可能改变未被直接写入的项目。
_GLOBAL = (
    "maintenance_project_contract", "maintenance_project_xsdd",
    "maintenance_source_order_assignment", "maintenance_demand_tombstone",
    "maintenance_demand_delete_intent_item",  # 已删同号需求单按删除时的挂靠快照判重。
    "f_maintenance_order", "f_maintenance_line", "maintenance_manual_cost_override",
    "f_sales_order", "maintenance_wbdd_import_receipt",
    "maintenance_ckd_head_row", "maintenance_ckd_line_row", "maintenance_ckd_import_batch",
    "maintenance_doc_head_row", "maintenance_doc_line_row", "maintenance_doc_import_batch",
    "dim_part", "product_categories",
)
# 由请求实时读取，不重做财务和数量计算。登录时间、失败计数不改变展示或授权。
_REQUEST = (
    "sys_user", "maintenance_project_user_assignment", "maintenance_project_alias",
    "part_alias", "part_pool", "part_pool_member", "sys_business_setting",
)
_USER_FIELDS = (
    "id, username, role, display_name, salesperson_name, is_active, permissions, "
    "template_code, template_version, template_perms, perm_overrides, token_version, deleted_at"
)
_LOCAL = {
    "maintenance_project": "project",
    "maintenance_collection_snapshot": "project",
    "maintenance_project_expense_attribution": "project",
    "maintenance_site_issue": "project",
    "maintenance_rkd_return_line": "receipt",
    "maintenance_site_issue_line": "issue",
    "maintenance_return_obligation": "issue",
}

# 仅合同 XSDD 回退读取成功的销售批次。退出候选集也要失效，预览、导入进度和
# 无匹配行的 UPDATE 不影响卡片或请求代次。实际导入的各事实表另有独立触发器。
_OLD_SALE = "(OLD.file_type = 'sales' AND OLD.status = 'success')"
_NEW_SALE = "(NEW.file_type = 'sales' AND NEW.status = 'success')"
_BATCH_CHANGES = {
    "insert": _NEW_SALE,
    "delete": _OLD_SALE,
    "update": f"""
        ({_OLD_SALE} OR {_NEW_SALE}) AND
        (OLD.id, OLD.file_type, OLD.status, OLD.uploaded_at) IS DISTINCT FROM
        (NEW.id, NEW.file_type, NEW.status, NEW.uploaded_at)
    """,
}


def _record_changes(kind: str, rows: str) -> str:
    # 旧、新归属都要刷新。只保存外键，读取/重建时用当时的 MVCC 快照解析挂靠。
    if kind == "issue":
        query = f"SELECT 'issue', issue_id FROM {rows}"
    else:
        query = f"SELECT 'project', project_id FROM {rows}"
        if kind == "receipt":
            query += f" UNION SELECT 'order', source_order_id FROM {rows} WHERE source_order_id IS NOT NULL"
    return f"""
        INSERT INTO public.maintenance_board_event (scope, target)
        {query}
        ON CONFLICT (writer, scope, target) DO NOTHING;
    """


def upgrade() -> None:
    # 无源表外键。删除源项目不应等待快照写锁，构建中的旧项目也不能阻挡删除。
    op.execute("""
        CREATE TABLE public.maintenance_board_snapshot (
            project_id varchar(36) PRIMARY KEY,
            payload jsonb NOT NULL,
            paid boolean NOT NULL,
            ratio numeric
        )
    """)
    op.execute("""
        CREATE TABLE public.maintenance_board_publication (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            generation bigint NOT NULL,
            business_day date NOT NULL,
            sources jsonb NOT NULL,
            rules text NOT NULL
        )
    """)
    # 不对一个共享版本行反复 UPDATE。按写事务和目标去重，避免批导逐行放大。
    op.execute("""
        CREATE TABLE public.maintenance_board_event (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            writer bigint NOT NULL DEFAULT txid_current(),
            scope text NOT NULL CHECK (scope IN ('global','request','project','order','issue')),
            target text,
            CHECK ((scope IN ('global','request')) = (target IS NULL)),
            UNIQUE NULLS NOT DISTINCT (writer, scope, target)
        )
    """)
    op.execute("""
        CREATE FUNCTION public.maintenance_board_notify() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO public.maintenance_board_event (scope) VALUES (TG_ARGV[0])
            ON CONFLICT (writer, scope, target) DO NOTHING;
            RETURN NULL;
        END
        $$
    """)
    for table in (*_GLOBAL, *_REQUEST):
        scope = "request" if table in _REQUEST else "global"
        update = f"UPDATE OF {_USER_FIELDS}" if table == "sys_user" else "UPDATE"
        op.execute(f"""
            CREATE TRIGGER maintenance_board_change AFTER INSERT OR DELETE OR {update} OR TRUNCATE
            ON public.{table} FOR EACH STATEMENT
            EXECUTE FUNCTION public.maintenance_board_notify('{scope}')
        """)
    for operation, condition in _BATCH_CHANGES.items():
        op.execute(f"""
            CREATE TRIGGER maintenance_board_{operation} AFTER {operation} ON public.sys_import_batch
            FOR EACH ROW WHEN ({condition})
            EXECUTE FUNCTION public.maintenance_board_notify('global')
        """)
    for kind in sorted(set(_LOCAL.values())):
        op.execute(f"""
            CREATE FUNCTION public.maintenance_board_{kind}() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    {_record_changes(kind, 'before_rows')}
                END IF;
                IF TG_OP <> 'DELETE' THEN
                    {_record_changes(kind, 'after_rows')}
                END IF;
                RETURN NULL;
            END
            $$
        """)
    for table, kind in _LOCAL.items():
        for operation, references in (
            ("insert", "NEW TABLE AS after_rows"),
            ("update", "OLD TABLE AS before_rows NEW TABLE AS after_rows"),
            ("delete", "OLD TABLE AS before_rows"),
        ):
            op.execute(f"""
                CREATE TRIGGER maintenance_board_{operation} AFTER {operation} ON public.{table}
                REFERENCING {references} FOR EACH STATEMENT
                EXECUTE FUNCTION public.maintenance_board_{kind}()
            """)
    for table in (*_LOCAL, "sys_import_batch"):
        op.execute(f"""
            CREATE TRIGGER maintenance_board_truncate AFTER TRUNCATE ON public.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.maintenance_board_notify('global')
        """)


def downgrade() -> None:
    for table in (*_GLOBAL, *_REQUEST):
        op.execute(f"DROP TRIGGER maintenance_board_change ON public.{table}")
    for table in (*_LOCAL, "sys_import_batch"):
        for operation in ("insert", "update", "delete", "truncate"):
            op.execute(f"DROP TRIGGER maintenance_board_{operation} ON public.{table}")
    for kind in ("notify", *sorted(set(_LOCAL.values()))):
        op.execute(f"DROP FUNCTION public.maintenance_board_{kind}()")
    op.execute("DROP TABLE public.maintenance_board_event, public.maintenance_board_snapshot, "
               "public.maintenance_board_publication")
