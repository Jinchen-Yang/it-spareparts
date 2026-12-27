"""采购和销售订单入库，包含销售税额回填及对账快照。"""
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.etl import mapping
from app.etl.loader_common import (
    _bump_workbooks_for_changed_orders,
    _chunks,
    _prelock_workbook_states,
    _resolve_line_parts,
    _upsert_aliases,
    _upsert_facts,
    _upsert_named_dim,
)
from app.etl.order_amount_snapshot import write_order_amount_snapshot
from app.etl.sales_receivable import write_sales_receivable
from app.etl.transform import SOFT_ERROR_TYPES, TransformResult
from app.models.dimensions import DimCustomer, DimSupplier
from app.models.maintenance import FMaintenanceOrder
from app.models.purchase import FPurchaseLine, FPurchaseOrder
from app.models.sales import FSalesLine, FSalesOrder, FSalesReconciliationSnapshot
from app.services.sales_reconciliation import SOURCE_IMPORT, snapshot_rows_from_orders

# 采购/销售行的导入自有 flag（anomaly.line_flags 决策树根只产出这两个）；
# profit.recompute 会追加派生 flag（no_cost/neg_margin/excluded_*），重导时
# 被覆盖回导入子集——该 flap 不算语义变化（changed_keys 判定的 compare_subset）。
_ORDER_LINE_IMPORT_FLAGS = frozenset({"zero_price", "amount_mismatch"})

# 可更新字段(upsert 修复模式)：排除主键 raw_*_id 与利润派生字段(recompute 专属)
_PURCHASE_ORDER_UPD = ["order_no", "order_date", "purchaser", "supplier_id",
                        "linked_sales_order_no", "linked_maintenance_order_no",
                        "source_type", "source_type_raw",
                        "amount_ex_tax", "tax_rate", "is_tax_inclusive", "tax_amount",
                        "amount_inc_tax", "data_status", "import_batch_id"]
_PURCHASE_LINE_UPD = ["order_id", "line_no", "part_id", "pn_std", "pn_raw", "description",
                       "brand", "machine_or_part", "unit", "qty", "unit_price", "line_amount",
                       "recent_purchase_price", "anomaly_flags", "import_batch_id"]
_SALES_ORDER_UPD = ["order_no", "order_date", "salesperson", "customer_id",
                     "business_type", "warehouse", "amount_ex_tax", "tax_rate",
                     "is_tax_inclusive", "tax_amount", "amount_inc_tax",
                     "data_status", "import_batch_id"]
_SALES_LINE_UPD = ["order_id", "line_no", "part_id", "pn_std", "pn_raw", "description",
                    "brand", "category_major", "category_minor", "machine_or_part", "unit",
                    "qty", "unit_price", "line_amount", "generic_product", "serial_numbers",
                    "anomaly_flags", "import_batch_id"]


def _wbdd_raw_ids_linked_to_sales(session: Session, sales_order_nos) -> list[str]:
    """XSDD 回退层（boss board #51）的桥：销售单号 → 挂靠它的 WBDD raw_order_id。"""
    nos = sorted({str(n) for n in sales_order_nos if n})
    if not nos:
        return []
    out: list[str] = []
    for chunk in _chunks(nos):
        out.extend(session.scalars(
            select(FMaintenanceOrder.raw_order_id).where(
                FMaintenanceOrder.linked_sales_order_no.in_(chunk),
            )
        ))
    return out


def _backfill_sales_tax_columns(session: Session, order_rows: list[dict],
                                inserted_raw_ids: set) -> int:
    """skip 模式补 NULL：已存在销售单的含税三件套（D-41）仅在库内为 NULL 时填入本文件值。

    语义与既有列完全一致地保守：只写三个新列，绝不触碰其余列与
    import_batch_id（ON CONFLICT 的 SET 只含这三列）；新插入的单
    （inserted_raw_ids）已带同值，跳过以免多算。按列各发一条 UPDATE
    （WHERE 限定该列确实要从 NULL 变非 NULL），RETURNING 行数按列累计 =
    真实补齐的列数。
    """
    tax_cols = ("is_tax_inclusive", "tax_amount", "amount_inc_tax")
    existing_rows = [r for r in order_rows if r["raw_order_id"] not in inserted_raw_ids]
    if not existing_rows:
        return 0
    filled = 0
    for chunk in _chunks(existing_rows):
        minimal = [{"raw_order_id": r["raw_order_id"], "order_no": r["order_no"],
                    "import_batch_id": r["import_batch_id"],
                    **{c: r[c] for c in tax_cols}} for r in chunk]
        for col in tax_cols:
            stmt = pg_insert(FSalesOrder).values(minimal)
            col_attr = getattr(FSalesOrder, col)
            coalesced = func.coalesce(col_attr, getattr(stmt.excluded, col))
            stmt = stmt.on_conflict_do_update(
                index_elements=[FSalesOrder.raw_order_id],
                set_={col: coalesced},
                where=col_attr.is_distinct_from(coalesced))
            # 按列统计：RETURNING 行数 = 该列真实从 NULL 补齐的单数
            filled += len(session.execute(
                stmt.returning(FSalesOrder.raw_order_id)).all())
    return filled


def _write_sales_reconciliation_snapshots(session: Session, result: TransformResult,
                                          batch_id: int, oid_map: dict[str, int],
                                          source: str = SOURCE_IMPORT) -> tuple[int, int]:
    """按 D-40 为本批次每个销售订单记一条快照观测，返回 (新增, 同批次已存在跳过)。

    (raw_order_id, import_batch_id) 唯一 → ON CONFLICT DO NOTHING：同一批次重放
    不产生重复行；不同批次各记一条（即使内容相同——A→B→A 不被内容去重吞掉，
    content_hash 仅供识别内容变化/报告）。金额空单元格一律 NULL（哈希与落库
    同形）。import_batch_id 即本观测所属批次；sales_order_id 关联当前订单
    行（订单在本事务已写入/已存在，导入路径必可解析）。行内容由
    sales_reconciliation.snapshot_rows_from_orders 统一构造（#396 S5，与历史
    原件回填同一事实源）；回填侧插入策略不同（先筛 existing），行内容一致。
    """
    rows = snapshot_rows_from_orders(
        result.orders, batch_id=batch_id, source=source, oid_map=oid_map)
    inserted = 0
    for chunk in _chunks(rows):
        stmt = pg_insert(FSalesReconciliationSnapshot).values(chunk).on_conflict_do_nothing(
            index_elements=[FSalesReconciliationSnapshot.raw_order_id,
                            FSalesReconciliationSnapshot.import_batch_id])
        inserted += len(session.execute(
            stmt.returning(FSalesReconciliationSnapshot.id)).all())
    return inserted, len(rows) - inserted


def _load_orders(session: Session, result: TransformResult, batch_id: int,
                 mode: str = "skip", operated_by: str | None = None,
                 audit_overwrites: bool = False) -> dict:
    upsert = (mode == "upsert")
    # 仅 upsert(覆盖)模式需留痕；skip 模式 ON CONFLICT DO NOTHING 不覆盖既有行
    audit = (operated_by, batch_id) if (upsert and audit_overwrites) else None
    is_sales = result.file_type == mapping.SALES
    # 0) K3 sales fallback：合同台账缺位项目的合同额证据来自挂靠 XSDD 的销售事实
    #    （boss board 回退层），销售头/行的业务字段实际变化使归属项目旧总表
    #    stale——与 WBDD 路径同一规则：先 probe+排序预锁 state，写后复核+bump。
    #    采购不写 V2 可见的项目合同/成本事实（成本只经 maintenance_cost.recompute
    #    派生，由 recompute 同事务 bump 覆盖），故此路径不挂 workbook 失效。
    linked_wbdd_raw_ids: list[str] = []
    prelocked_states: dict = {}
    previous_order_no_by_raw: dict[str, str] = {}
    previous_line_order_no_by_raw: dict[str, str] = {}
    if is_sales:
        incoming_order_raw_ids = sorted(result.orders)
        if incoming_order_raw_ids:
            previous_order_no_by_raw = dict(session.execute(
                select(FSalesOrder.raw_order_id, FSalesOrder.order_no).where(
                    FSalesOrder.raw_order_id.in_(incoming_order_raw_ids)
                )
            ).all())
        incoming_line_raw_ids = sorted(
            str(line["raw_line_id"])
            for line in result.lines
            if line.get("raw_line_id")
        )
        if incoming_line_raw_ids:
            previous_line_order_no_by_raw = dict(session.execute(
                select(FSalesLine.raw_line_id, FSalesOrder.order_no)
                .join(FSalesOrder, FSalesOrder.id == FSalesLine.order_id)
                .where(FSalesLine.raw_line_id.in_(incoming_line_raw_ids))
            ).all())
        # 同一 raw_order_id/raw_line_id 可在 upsert 中被修正到新销售单号。
        # 旧单号的回退证据会同时消失，故预锁集合必须覆盖 old+new；只锁新单号
        # 会漏掉仍引用旧单号的 WBDD 项目，使旧工作簿继续显示过期合同额。
        candidate_order_nos = {
            str(order["order_no"])
            for order in result.orders.values()
            if order.get("order_no")
        } | set(previous_order_no_by_raw.values()) | set(previous_line_order_no_by_raw.values())
        linked_wbdd_raw_ids = _wbdd_raw_ids_linked_to_sales(
            session, candidate_order_nos)
        prelocked_states = _prelock_workbook_states(session, linked_wbdd_raw_ids)
    # 1) 商品身份解析（别名/合并重定向 + 建档）+ alias
    resolution, new_parts = _resolve_line_parts(session, result.lines, is_sales)
    _upsert_aliases(session, result.lines, resolution)

    # 2) 供应商 / 客户
    orders = result.orders
    if is_sales:
        cust_rows = [{
            "name_raw": o["customer_name"], "name_normalized": o["customer_name"],
            "customer_type": o.get("customer_type"), "customer_source": o.get("customer_source"),
            "city": o.get("customer_city"),
        } for o in orders.values() if o.get("customer_name")]
        cust_id = _upsert_named_dim(session, DimCustomer, cust_rows,
                                    ["name_normalized", "customer_type", "customer_source", "city"])
    else:
        sup_rows = [{
            "name_raw": o["supplier_name_raw"], "name_normalized": o["supplier_name_normalized"],
            "supplier_code": o.get("supplier_code"), "supplier_type": o.get("supplier_type"),
            "source_channel": o.get("supplier_source_channel"),
        } for o in orders.values() if o.get("supplier_name_raw")]
        sup_id = _upsert_named_dim(session, DimSupplier, sup_rows,
                                   ["name_normalized", "supplier_code", "supplier_type",
                                    "source_channel"])

    # 3) 订单头
    order_model = FSalesOrder if is_sales else FPurchaseOrder
    order_rows = []
    for o in orders.values():
        base = {
            "raw_order_id": o["raw_order_id"], "order_no": o["order_no"],
            "order_date": o["order_date"], "amount_ex_tax": o["amount_ex_tax"],
            "tax_rate": o["tax_rate"], "data_status": o["data_status"],
            "import_batch_id": batch_id,
        }
        if is_sales:
            base.update({
                "salesperson": o.get("salesperson"),
                "customer_id": cust_id.get(o.get("customer_name")),
                "business_type": o.get("business_type"), "warehouse": o.get("warehouse"),
                # D-41 含税三件套：插入即写；upsert 经 _SALES_ORDER_UPD 覆盖；
                # skip 对既有单只补 NULL（_backfill_sales_tax_columns），不动非空值。
                "is_tax_inclusive": o.get("is_tax_inclusive"),
                "tax_amount": o.get("tax_amount"),
                "amount_inc_tax": o.get("amount_inc_tax"),
            })
        else:
            base.update({
                "purchaser": o.get("purchaser"),
                "supplier_id": sup_id.get(o.get("supplier_name_raw")),
                "source_type": o.get("source_type"), "source_type_raw": o.get("source_type_raw"),
                "linked_sales_order_no": o.get("linked_sales_order_no"),
                "linked_maintenance_order_no": o.get("linked_maintenance_order_no"),
                "is_tax_inclusive": o.get("is_tax_inclusive"),
                "tax_amount": o.get("tax_amount"),
                "amount_inc_tax": o.get("amount_inc_tax"),
            })
        order_rows.append(base)
    order_upd_cols = (_SALES_ORDER_UPD if is_sales else _PURCHASE_ORDER_UPD) if upsert else None
    order_stats = _upsert_facts(session, order_model, order_rows, order_model.raw_order_id,
                                order_upd_cols, audit=audit, track_changed=is_sales)
    # raw_order_id -> id（含已存在的）
    raw_ids = [o["raw_order_id"] for o in orders.values()]
    oid_map = dict(session.execute(
        select(order_model.raw_order_id, order_model.id).where(order_model.raw_order_id.in_(raw_ids))
    ).all())

    # 3.5) D-40/D-41 销售单增量：skip 模式给既有单的含税三件套只补 NULL；
    #      文件带对账区列时（skip 与 upsert 都）为每单追加快照。
    sales_tax_backfilled = 0
    recon_stats: dict = {}
    if is_sales:
        write_sales_receivable(session, orders, batch_id)
        if not upsert:
            sales_tax_backfilled = _backfill_sales_tax_columns(
                session, order_rows, set(order_stats["changed_keys"]))
        if result.has_reconciliation_columns:
            inserted, skipped_same_batch = _write_sales_reconciliation_snapshots(
                session, result, batch_id, oid_map)
            # skipped_same_batch：同批次已存在的观测数——正常导入每批新建、
            # 文件内每单聚合为一条，恒为 0；仅同批次重放（防御路径）时非 0
            recon_stats = {"sales_recon_snapshots_inserted": inserted,
                           "sales_recon_snapshots_skipped_same_batch": skipped_same_batch}
        else:
            recon_stats = {"sales_recon_snapshots_missing_columns": len(orders)}
        # 对账区坏值警告（#396 S10）：行/单已照常入库、仅对账字段置 NULL，
        # 不计 fact_rows_error（软标记），行级计数单列供报告展示
        recon_stats["reconciliation_value_warnings"] = sum(
            1 for e in result.errors
            if e.error_type in ("bad_reconciliation_amount",
                                "bad_source_modified_time"))

    else:
        for field in mapping.PURCHASE_TAIL_PAYMENT_COLUMNS.values():
            write_order_amount_snapshot(
                session, FPurchaseOrder.__table__, orders, batch_id,
                field, field.removesuffix("_amount") + "_batch_id",
            )

    # 4) 明细行
    line_model = FSalesLine if is_sales else FPurchaseLine
    line_rows = []
    for ln in result.lines:
        base = {
            "raw_line_id": ln["raw_line_id"], "order_id": oid_map[ln["_order_raw_id"]],
            "line_no": ln["line_no"], "part_id": resolution[ln["pn_raw"]][0],
            "pn_std": ln["pn_std"], "pn_raw": ln["pn_raw"],
            "description": ln["description"], "brand": ln["brand"],
            "machine_or_part": ln["machine_or_part"], "unit": ln["unit"],
            "qty": ln["qty"], "unit_price": ln["unit_price"], "line_amount": ln["line_amount"],
            "anomaly_flags": ln["anomaly_flags"], "import_batch_id": batch_id,
        }
        if is_sales:
            base.update({
                "category_major": ln.get("category_major"), "category_minor": ln.get("category_minor"),
                "generic_product": ln.get("generic_product"), "serial_numbers": ln.get("serial_numbers"),
            })
        else:
            base["recent_purchase_price"] = ln["recent_purchase_price"]
        line_rows.append(base)
    line_upd_cols = (_SALES_LINE_UPD if is_sales else _PURCHASE_LINE_UPD) if upsert else None
    line_stats = _upsert_facts(session, line_model, line_rows, line_model.raw_line_id,
                               line_upd_cols, audit=audit, track_changed=is_sales,
                               compare_subset=(
                                   {"anomaly_flags": _ORDER_LINE_IMPORT_FLAGS}
                                   if is_sales else None
                               ))

    # 5) sales fallback 失效：变化单号 → 挂靠 WBDD → 归属项目各 bump 一次（写后复核
    #    发现预锁集合外项目则 fail closed 整批回滚，见 _bump_workbooks_for_changed_orders）。
    bumped_projects: list[str] = []
    if is_sales:
        line_order_raw = {ln["raw_line_id"]: ln["_order_raw_id"] for ln in result.lines}
        current_order_no_by_raw = dict(session.execute(
            select(FSalesOrder.raw_order_id, FSalesOrder.order_no).where(
                FSalesOrder.raw_order_id.in_(sorted(line_order_raw.values()))
            )
        ).all())
        current_line_order_no_by_raw = dict(session.execute(
            select(FSalesLine.raw_line_id, FSalesOrder.order_no)
            .join(FSalesOrder, FSalesOrder.id == FSalesLine.order_id)
            .where(FSalesLine.raw_line_id.in_(sorted(line_order_raw)))
        ).all()) if line_order_raw else {}
        changed_nos: set[str] = set()
        for raw in order_stats["changed_keys"]:
            if current := current_order_no_by_raw.get(raw):
                changed_nos.add(current)
            if previous := previous_order_no_by_raw.get(raw):
                changed_nos.add(previous)
        for raw_line_id in line_stats["changed_keys"]:
            # skip 模式可能保留既有 header，却插入一个来自“新单号”文件的
            # 新 line；此时 input order_no 不是数据库真正 parent。必须读回
            # current parent，不能按 incoming payload 推断。
            if current := current_line_order_no_by_raw.get(raw_line_id):
                changed_nos.add(current)
            if previous := previous_line_order_no_by_raw.get(raw_line_id):
                changed_nos.add(previous)
        bumped_projects = _bump_workbooks_for_changed_orders(
            session,
            prelocked=prelocked_states,
            source_order_ids=linked_wbdd_raw_ids,
            changed_source_order_ids=_wbdd_raw_ids_linked_to_sales(session, changed_nos),
        )

    counts = {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": line_stats["inserted"],
        "fact_rows_updated": line_stats["updated"],
        "fact_rows_skipped": line_stats["skipped"],
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "orders_inserted": order_stats["inserted"],
        "orders_updated": order_stats["updated"],
        "import_mode": mode,
        "new_parts": new_parts,
        "workbook_projects_bumped": len(bumped_projects),
    }
    if is_sales:
        counts.update(recon_stats)
        counts["sales_tax_columns_backfilled"] = sales_tax_backfilled
    return counts
