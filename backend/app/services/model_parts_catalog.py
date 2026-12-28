"""机型目录与原始 PN 匹配；读模型只投影经核定的机型归属。"""

import hashlib
import unicodedata
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import case, func, literal_column, or_, select
from sqlalchemy.orm import Session

from app.models.dimensions import DimPart, PartAlias
from app.models.master_data import ProductSpec
from app.models.model_parts import (
    MachineModel,
    MachineModelCommand,
    MachineModelEvidence,
    MachineModelMember,
    MachineModelName,
    MachineModelPending,
)
from app.schemas.model_parts import PN_EDGE_SPACE
from app.services.resale_catalog_matching import (
    like_pattern,
    search_condition,
    search_terms,
)
from app.services.resale_pn_lookup import MAX_MERGE_HOPS


def key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip(PN_EDGE_SPACE).lower()


def _sql_key(column):
    return func.lower(func.btrim(func.normalize(column, literal_column("NFKC")), PN_EDGE_SPACE))


def revision(db: Session) -> int:
    return db.scalar(select(func.max(MachineModelCommand.revision))) or 0


def canonical_ids(db: Session, ids) -> dict[int, int]:
    """按层批读现存合并链，关系保留原 ID；撤销合并时可还原。"""
    ids = set(ids)
    pending = ids
    nodes = {}
    for _ in range(MAX_MERGE_HOPS + 1):
        if not pending:
            break
        query = select(DimPart.id, DimPart.status, DimPart.merged_into_id).where(DimPart.id.in_(pending))
        if db.info.get("model_parts_lock_identities"):
            # 主档合并可能先锁父级再改子级。遇到正在改写的身份就退回，避免反向等锁。
            query = query.order_by(DimPart.id).with_for_update(read=True, nowait=True)
        rows = db.execute(query)
        for pid, status, parent in rows:
            nodes[pid] = parent if status == "merged" else pid
        pending = {nodes[pid] for pid in pending if pid in nodes} - nodes.keys()
    result = {}
    for original in ids:
        pid = original
        for _ in range(MAX_MERGE_HOPS + 1):
            if pid not in nodes:
                break
            if nodes[pid] == pid:
                result[original] = pid
                break
            pid = nodes[pid]
        if original not in result:
            raise HTTPException(409, "备件身份已变更且无法解析，请核对主数据库")
    return result


def lookup(db: Session, raws: list[str]) -> dict[str, set[int]]:
    """原号整值比对；保持固件、后缀与内部分隔符，规范 PN 优先于已有别名。"""
    keys = {key(raw) for raw in raws} - {""}
    if not keys:
        return {}
    exact = defaultdict(set)
    aliases = defaultdict(set)
    # PostgreSQL 的 lower() 受 locale 影响；例如 İ 和词尾 Σ 与浏览器可能不同。
    # 纯 ASCII 用固定排序规则粗筛，有 Unicode 查询时同时覆盖非 ASCII 原号索引。
    ascii_keys = {k for k in keys if k.isascii()}

    def prefilter(column):
        ascii_match = _sql_key(column.collate("C")).in_(ascii_keys)
        if ascii_keys == keys:
            return ascii_match
        return or_(ascii_match, column.op("~")(literal_column("'[^ -~]'")))

    for raw, pid in db.execute(select(DimPart.pn_std, DimPart.id).where(prefilter(DimPart.pn_std))):
        name = key(raw)
        if name in keys:
            exact[name].add(pid)
    for raw, pid in db.execute(
        select(PartAlias.pn_raw, PartAlias.part_id).where(
            prefilter(PartAlias.pn_raw),
            PartAlias.status == "active",
            PartAlias.part_id.is_not(None),
        )
    ):
        name = key(raw)
        if name in keys:
            aliases[name].add(pid)
    source_ids = {pid for name in keys for pid in (exact[name] or aliases[name])}
    current = canonical_ids(db, source_ids)
    return {name: {current[pid] for pid in (exact[name] or aliases[name])} for name in keys}


def _categories(part: DimPart, groups: bool) -> dict:
    if not groups:
        return {"category": part.category_minor or part.category_major or "未分类"}
    major = (part.category_major or "").strip(PN_EDGE_SPACE)
    minor = (part.category_minor or "").strip(PN_EDGE_SPACE)
    return {"majorCategory": major or minor or "未分类", "category": minor or major or "未分类"}


def part_views(db: Session, ids, *, stock_fields: bool = True, groups: bool = False) -> list[dict]:
    ids = set(ids)
    if not ids:
        return []
    aliases = defaultdict(list)
    for pid, value in db.execute(
        select(PartAlias.part_id, PartAlias.pn_raw)
        .where(PartAlias.part_id.in_(ids), PartAlias.status == "active")
        .order_by(PartAlias.id)
    ):
        aliases[pid].append(value)
    specs = defaultdict(list)
    for pid, value, unit in db.execute(
        select(ProductSpec.part_id, ProductSpec.spec_value, ProductSpec.spec_unit)
        .where(ProductSpec.part_id.in_(ids))
        .order_by(ProductSpec.part_id, ProductSpec.spec_key)
    ):
        specs[pid].append(
            value if not unit or value.casefold().endswith(unit.casefold()) else f"{value} {unit}"
        )
    return [
        {
            "id": str(p.id),
            "pn": p.pn_std,
            "name": p.summary or p.description or p.pn_std,
            **_categories(p, groups),
            "aliases": [a for a in aliases[p.id] if key(a) != key(p.pn_std)],
            "specs": list(dict.fromkeys(specs[p.id])),
            **({"good": None, "bad": None} if stock_fields else {}),
        }
        for p in db.scalars(select(DimPart).where(DimPart.id.in_(ids)).order_by(DimPart.pn_std, DimPart.id))
    ]


def candidates(db, body):
    if body.pns is not None:
        # 以原号为键返回主库实际解析结果。旧规范名已经合并时，一个活动档案
        # 的全局别名可以碰巧等于它；前端不能从档案集合反推每行的身份。
        matches = lookup(db, body.pns)
        normalized = {key(raw) for raw in body.pns}
        return {
            "parts": part_views(db, {pid for ids in matches.values() for pid in ids}),
            "matches": {
                name: [str(pid) for pid in sorted(matches.get(name, ()))] for name in sorted(normalized)
            },
        }
    q = body.q
    columns = [
        DimPart.pn_std,
        DimPart.description,
        DimPart.summary,
        DimPart.category_minor,
        DimPart.category_major,
    ]
    statement = select(DimPart.id).where(DimPart.status == "active")
    for term in search_terms(q):
        statement = statement.where(
            or_(
                search_condition(columns, term),
                DimPart.id.in_(
                    select(PartAlias.part_id).where(
                        PartAlias.status == "active", PartAlias.pn_raw.ilike(like_pattern(term), escape="\\")
                    )
                ),
            )
        )
    rank = case(
        (_sql_key(DimPart.pn_std) == key(q), 0),
        (
            DimPart.id.in_(
                select(PartAlias.part_id).where(
                    PartAlias.status == "active", _sql_key(PartAlias.pn_raw) == key(q)
                )
            ),
            1,
        ),
        else_=2,
    )
    ids = list(db.scalars(statement.order_by(rank, DimPart.pn_std, DimPart.id).limit(50)))
    rows = {int(p["id"]): p for p in part_views(db, ids)}
    return {"parts": [rows[pid] for pid in ids]}


def membership_version(model_id: int, canonical_id: int, originals) -> str:
    # 主库合并/撤销可改变一条界面归属背后的原始行，而无需写本模块修订。
    material = f"{model_id}:{canonical_id}:" + ",".join(str(pid) for pid in sorted(originals))
    return hashlib.sha256(material.encode("ascii")).hexdigest()


def evidence_view(row, status: str) -> dict:
    return {
        "rawPns": list(row.raw_pns),
        "position": row.position,
        "condition": row.condition,
        "source": row.source,
        "status": status,
    }


def member_groups(db: Session, model_id: int | None = None, *, selected: set[int] | None = None) -> dict:
    """按当前规范身份分组，保留所有原始归属及稳定的次序。"""
    query = (
        select(MachineModelMember)
        .join(MachineModel, MachineModelMember.model_id == MachineModel.id)
        .where(MachineModel.archived_at.is_(None))
    )
    if model_id is not None:
        query = query.where(MachineModelMember.model_id == model_id)
    if selected is not None:
        # 主档合并和撤销都会先锁规范 PN。先固定它们，再向回查找这次选中的全部原始归属。
        # 直接按归属表 part_id 筛选会漏掉已合并 PN，锁整池则会和无关档案编辑互相阻塞。
        current = canonical_ids(db, selected)
        if any(pid != target for pid, target in current.items()):
            raise HTTPException(409, "备件身份已更新，请刷新后重新选择")
        origins = select(DimPart.id).where(DimPart.id.in_(selected)).cte("selected_origins", recursive=True)
        origins = origins.union(select(DimPart.id).join(origins, DimPart.merged_into_id == origins.c.id))
        query = query.where(MachineModelMember.part_id.in_(select(origins.c.id)))
    rows = list(db.scalars(query.order_by(MachineModelMember.model_id, MachineModelMember.part_id)))
    targets = canonical_ids(db, {r.part_id for r in rows})
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row.model_id, targets[row.part_id])].append(row)
    return grouped


def stored_evidence(db: Session, model_id: int | None = None) -> dict:
    query = (
        select(MachineModelEvidence)
        .join(MachineModel, MachineModelEvidence.model_id == MachineModel.id)
        .where(MachineModel.archived_at.is_(None))
    )
    if model_id is not None:
        query = query.where(MachineModelEvidence.model_id == model_id)
    result = defaultdict(list)
    for row in db.scalars(query.order_by(MachineModelEvidence.id)):
        result[(row.model_id, row.part_id)].append(evidence_view(row, row.status))
    return result


def origin_evidence(member, stored: dict) -> list[dict]:
    # 兼容仍只有旧归属行的数据库。拼接过的历史字段只保留原文，留待人工重核。
    return stored.get((member.model_id, member.part_id)) or [evidence_view(member, "needs_review")]


def legacy_detail(details: list[dict]) -> dict:
    for detail in details:
        if detail["status"] == "confirmed":
            return {k: detail[k] for k in ("position", "condition", "source", "rawPns")}
    return {"position": "", "condition": "", "source": "", "rawPns": []}


def member_annotations(origins):
    quantities = {row.quantity for row in origins if row.quantity is not None}
    return {
        "quantity": next(iter(quantities)) if len(quantities) == 1 and not any(r.quantity_needs_review for r in origins) else None,
        "note": joined(*(row.note for row in origins)),
    }


def member_group_name(origins) -> str | None:
    # 主档合并后原归属仍各自保留。多个自定义组冲突时回到自动分类，待人工重新分组。
    names = {row.group_name for row in origins if row.group_name is not None}
    return next(iter(names)) if len(names) == 1 else None


def member_projection(
    model_id: int, part_id: int, origins: list, stored: dict, version: int, *, groups: bool = False
) -> dict:
    details = [detail for row in origins for detail in origin_evidence(row, stored)]
    return {
        "modelId": str(model_id),
        "partId": str(part_id),
        "membershipVersion": membership_version(model_id, part_id, (row.part_id for row in origins)),
        **({"evidence": details} if version >= 2 else legacy_detail(details)),
        **(member_annotations(origins) if version >= 3 else {}),
        **({"groupName": member_group_name(origins)} if groups else {}),
    }


def pending_view(row, candidate_ids, *, current=False) -> dict:
    return {
        "id": str(row.id),
        "modelId": str(row.model_id),
        "rawPn": row.raw_pn,
        "position": row.position,
        "condition": row.condition,
        "source": row.source,
        "reason": ("ambiguous" if candidate_ids else "unknown") if current else row.reason,
        "candidateIds": [str(pid) for pid in sorted(set(candidate_ids))],
    }


def joined(*values: str) -> str:
    return " / ".join(dict.fromkeys(value for value in values if value))


def pending_choices(db: Session, rows: list) -> dict[int, set[int]]:
    matches = lookup(db, [row.raw_pn for row in rows if not row.copied_member])
    copied = canonical_ids(db, {int(row.copied_member["partId"]) for row in rows if row.copied_member})
    return {
        row.id: {copied[int(row.copied_member["partId"])]} if row.copied_member else matches[key(row.raw_pn)]
        for row in rows
    }


def catalog(db: Session, version: int = 1, *, stock_fields: bool = True, groups: bool = False) -> dict:
    models = {
        m.id: {"id": str(m.id), "brand": m.brand, "name": m.name, "aliases": []}
        for m in db.scalars(
            select(MachineModel).where(MachineModel.archived_at.is_(None)).order_by(MachineModel.id)
        )
    }
    for row in db.scalars(
        select(MachineModelName)
        .where(MachineModelName.model_id.in_(models), MachineModelName.is_primary.is_(False))
        .order_by(MachineModelName.id)
    ):
        models[row.model_id]["aliases"].append(row.name)
    grouped = member_groups(db)
    stored = stored_evidence(db)
    pending = list(
        db.scalars(
            select(MachineModelPending)
            .where(MachineModelPending.model_id.in_(models))
            .order_by(MachineModelPending.id)
        )
    )
    current_choices = pending_choices(db, pending)
    pending_rows = []
    visible_ids = {pid for _, pid in grouped}
    for row in pending:
        choices = current_choices[row.id]
        visible_ids.update(choices)
        view = pending_view(row, choices, current=True)
        pending_rows.append(view)
    return {
        "version": version,
        "revision": revision(db),
        "models": list(models.values()),
        "parts": part_views(db, visible_ids, stock_fields=stock_fields, groups=groups),
        "members": [
            member_projection(mid, pid, origins, stored, version, groups=groups)
            for (mid, pid), origins in grouped.items()
        ],
        "pending": pending_rows,
    }
