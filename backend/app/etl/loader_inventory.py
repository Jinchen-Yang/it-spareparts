"""按型号和仓库汇总库存，写入快照并记录覆盖审计。"""
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.etl.loader_common import (
    _audit_overwrites,
    _chunks,
    _jsonable,
    _log,
    _resolve_line_parts,
    _upsert_aliases,
)
from app.etl.transform import SOFT_ERROR_TYPES, TransformResult
from app.models.inventory import Inventory


def _load_inventory(session: Session, result: TransformResult, batch_id: int, snapshot_date: date,
                    operated_by: str | None = None, audit_overwrites: bool = False) -> dict:
    # K3 核查：库存快照只进 inventory 表，不是任何项目工作簿（V2）可见事实——
    # 项目成本口径只由 maintenance_cost.recompute 从采购/销售事实派生，故本路径
    # 不挂 workbook revision 失效（写了也只是冗余 bump）。
    # 1) 商品身份解析（与订单路径同口径：别名/合并重定向）+ alias
    resolution, new_parts = _resolve_line_parts(session, result.inventory, is_sales=False)
    _upsert_aliases(session, result.inventory, resolution)

    # 2) 同 (pn_std, warehouse) 求和（实测 15 组重复，§摸底）。
    #    物理键是 pn_std+warehouse，每组只能落一个 part_id。身份选择规则（确定化，
    #    与行迭代顺序无关）：优先「未被重定向」成员（canonical==组 pn_std）；
    #    若全员重定向，取候选 part_id 最小者。若组内重定向到多个不同 part（极罕见：
    #    两个仅大小写不同的 pn_raw 各自被别名指向不同型号），告警——合并后的数量
    #    会整体记到选中型号，另一型号的库存可见性丢失。
    agg: dict[tuple, dict] = {}
    for r in result.inventory:
        key = (r["pn_std"], r["warehouse"])
        pid, canonical = resolution[r["pn_raw"]]
        is_identity = canonical == r["pn_std"]
        if key not in agg:
            agg[key] = {**r, "source_qty": Decimal("0"),
                        "_part_id": pid, "_identity": is_identity, "_targets": set()}
        g = agg[key]
        g["source_qty"] += r["source_qty"]
        g["_targets"].add(pid)
        # 身份优先级：identity 成员 > 非 identity；同级取 part_id 最小（确定化）
        better = (is_identity and not g["_identity"]) or \
                 (is_identity == g["_identity"] and pid < g["_part_id"])
        if better:
            g["_part_id"], g["_identity"] = pid, is_identity
    for key, g in agg.items():
        if len(g["_targets"]) > 1:
            _log.warning("库存组 %s 重定向到多个型号 %s，数量归到 part_id=%s",
                         key, sorted(g["_targets"]), g["_part_id"])

    rows = [{
        "raw_inventory_id": r["raw_inventory_id"], "part_id": r["_part_id"],
        "pn_std": r["pn_std"], "warehouse": r["warehouse"], "source_qty": r["source_qty"],
        "description": r["description"], "brand": r["brand"],
        "machine_or_part": r["machine_or_part"], "unit": r["unit"],
        "snapshot_date": snapshot_date, "import_batch_id": batch_id,
    } for r in agg.values()]

    # 覆盖留痕（🥉/§3）：库存快照恒覆盖 source_qty（latest-wins），先取既有量，量变则记 before/after。
    before_q: dict[tuple, tuple] = {}
    if audit_overwrites:
        wh_pairs = {(r["pn_std"], r["warehouse"]) for r in rows}
        pn_list = list({r["pn_std"] for r in rows})
        for chunk in _chunks(pn_list):
            for iid, pn, wh, sq, pid in session.execute(
                select(Inventory.id, Inventory.pn_std, Inventory.warehouse,
                       Inventory.source_qty, Inventory.part_id)
                .where(Inventory.pn_std.in_(chunk))
            ).all():
                if (pn, wh) in wh_pairs:
                    before_q[(pn, wh)] = (iid, sq, pid)

    # 3) upsert (pn_std,warehouse)：覆盖 source_qty/snapshot/批次，不动 manual_qty/is_qty_overridden/safety_stock
    for chunk in _chunks(rows):
        stmt = pg_insert(Inventory).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Inventory.pn_std, Inventory.warehouse],
            set_={
                "source_qty": stmt.excluded.source_qty,
                "snapshot_date": stmt.excluded.snapshot_date,
                "part_id": stmt.excluded.part_id,
                "description": stmt.excluded.description, "brand": stmt.excluded.brand,
                "machine_or_part": stmt.excluded.machine_or_part, "unit": stmt.excluded.unit,
                "import_batch_id": stmt.excluded.import_batch_id,
            },
        )
        session.execute(stmt)

    if audit_overwrites and before_q:
        entries = []
        for r in rows:
            prev = before_q.get((r["pn_std"], r["warehouse"]))
            if prev is None:
                continue
            iid, old_qty, old_pid = prev
            # 数量或商品身份(part_id，别名/合并改判后可变)任一变化都留痕（与订单行口径一致）
            if old_qty != r["source_qty"] or old_pid != r["part_id"]:
                entries.append((iid,
                    {"source_qty": _jsonable(old_qty), "part_id": old_pid},
                    {"source_qty": _jsonable(r["source_qty"]), "part_id": r["part_id"],
                     "snapshot_date": _jsonable(snapshot_date)}))
        _audit_overwrites(session, "inventory_overwrite", "inventory", entries, operated_by, batch_id)

    return {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": len(rows),
        "fact_rows_skipped": 0,
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "rows_excluded_warehouse": result.rows_excluded_warehouse,
        "merged_pn_warehouse": len(result.inventory) - len(rows),
        "new_parts": new_parts,
    }
