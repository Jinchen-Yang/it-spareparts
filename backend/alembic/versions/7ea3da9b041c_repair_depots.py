"""D-0089 分开委内总管与承办人，冻结历史返还占用。"""

from alembic import op
import sqlalchemy as sa

revision = "7ea3da9b041c"
down_revision = "8a7ee280df36"
branch_labels = None
depends_on = None

_ORDER = "maintenance_repair_order"
_LINE = "maintenance_repair_order_line"


def _deductions(*, reference_only: bool) -> None:
    # 装过交接的库在外层合并商城实扣，替换内层以保留外层视图、依赖与授权。
    # 独立库没有内层，安装交接时 20_returns.sql 使用同一计算式。
    amount = "source_reserved_qty" if reference_only else "qty"
    op.execute(f"""
        DO $install$
        DECLARE
            target text := CASE WHEN to_regclass('public.v_repair_only_deductions') IS NULL
                THEN 'v_repair_receipt_deductions' ELSE 'v_repair_only_deductions' END;
        BEGIN
            EXECUTE format($view$
                CREATE OR REPLACE VIEW public.%I AS
                WITH legacy AS (
                    SELECT s.receipt_id, sum(s.qty)::bigint AS legacy_qty
                    FROM public.maintenance_repair_record_source s
                    JOIN public.maintenance_repair_record r ON r.record_id=s.record_id AND r.status='active'
                    GROUP BY s.receipt_id
                ), reserved AS (
                    SELECT source_receipt_id AS receipt_id, sum({amount})::bigint AS order_qty
                    FROM public.maintenance_repair_order_line
                    WHERE source_receipt_id IS NOT NULL AND {amount}>0
                    GROUP BY source_receipt_id
                )
                SELECT receipt_id, coalesce(legacy_qty,0)::bigint AS legacy_qty,
                       coalesce(order_qty,0)::bigint AS order_qty
                FROM legacy FULL JOIN reserved USING (receipt_id)
            $view$, target);
        END
        $install$
    """)


def _deduction_guard(*, reference_only: bool) -> None:
    freeze = """
            IF TG_OP = 'UPDATE' AND NEW.source_reserved_qty > 0 AND (
                NEW.source_receipt_id IS DISTINCT FROM OLD.source_receipt_id
                OR NEW.source_reserved_qty > OLD.source_reserved_qty
            ) THEN
                RAISE EXCEPTION 'historical repair reservation cannot increase' USING ERRCODE = '23514';
            END IF;
    """ if reference_only else ""
    # 普通参考行不进入容量校验，不对已经更正的来源作二次占用或锁定。
    old_reserved = "AND OLD.source_reserved_qty > 0" if reference_only else ""
    new_reserved = "AND NEW.source_reserved_qty > 0" if reference_only else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.trg_repair_order_deduction_guard()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        BEGIN
            {freeze}
            IF TG_OP <> 'INSERT' AND OLD.source_receipt_id IS NOT NULL {old_reserved} THEN
                PERFORM public.assert_repair_deduction_within_receipt(OLD.source_receipt_id);
            END IF;
            IF TG_OP <> 'DELETE' AND NEW.source_receipt_id IS NOT NULL {new_reserved}
                AND (TG_OP = 'INSERT' OR NEW.source_receipt_id IS DISTINCT FROM OLD.source_receipt_id)
            THEN
                PERFORM public.assert_repair_deduction_within_receipt(NEW.source_receipt_id);
            END IF;
            RETURN NULL;
        END
        $function$
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(_ORDER, sa.Column("manager_id", sa.Integer(), sa.ForeignKey("sys_user.id")))
    op.create_index("ix_repair_order_manager", _ORDER, ["manager_id", "created_at"])
    op.drop_constraint("ck_repair_order_route", _ORDER, type_="check")
    op.create_check_constraint(
        "ck_repair_order_route", _ORDER,
        "(route IN ('pool', 'direct', 'assigned', 'claimed') AND manager_id IS NULL) OR "
        "(route = 'managed' AND mode = 'internal' AND (manager_id IS NOT NULL OR assignee_id IS NULL)) OR "
        "(route = 'external' AND mode = 'external' AND manager_id IS NULL)",
    )
    op.add_column(_LINE, sa.Column("source_reserved_qty", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint(
        "ck_repair_order_line_reservation", _LINE,
        "source_reserved_qty BETWEEN 0 AND qty AND (source_reserved_qty = 0 OR source_receipt_id IS NOT NULL)",
    )
    # 在事务内持有表独占锁。原触发器不应把旧行的初始化解释为新占用。
    op.execute("DROP TRIGGER trg_repair_order_source_deduction_guard ON public.maintenance_repair_order_line")
    op.execute("""
        UPDATE public.maintenance_repair_order_line
        SET source_reserved_qty = qty WHERE source_receipt_id IS NOT NULL
    """)
    _deductions(reference_only=True)
    _deduction_guard(reference_only=True)
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_repair_order_source_deduction_guard
        AFTER INSERT OR UPDATE OR DELETE ON public.maintenance_repair_order_line
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.trg_repair_order_deduction_guard()
    """)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE maintenance_repair_order, maintenance_repair_order_line IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $check$
        BEGIN
            IF EXISTS (SELECT FROM public.maintenance_repair_order WHERE route IN ('managed', 'external'))
              OR EXISTS (SELECT FROM public.maintenance_repair_order_line
                         WHERE source_receipt_id IS NOT NULL AND source_reserved_qty <> qty)
            THEN
                RAISE EXCEPTION 'refusing repair downgrade with retained references or new dispatch routes';
            END IF;
        END
        $check$
    """)
    _deduction_guard(reference_only=False)
    _deductions(reference_only=False)
    op.drop_constraint("ck_repair_order_line_reservation", _LINE, type_="check")
    op.drop_column(_LINE, "source_reserved_qty")
    op.drop_constraint("ck_repair_order_route", _ORDER, type_="check")
    op.create_check_constraint(
        "ck_repair_order_route", _ORDER, "route IN ('pool', 'direct', 'assigned', 'claimed')",
    )
    op.drop_index("ix_repair_order_manager", table_name=_ORDER)
    op.drop_column(_ORDER, "manager_id")
