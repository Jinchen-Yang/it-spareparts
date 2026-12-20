"""机型池管理。批处理以原始备件 ID 携带证据，目标池再按当前主库身份展示。"""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select

from app.models.dimensions import DimPart
from app.models.model_parts import (
    MachineModel,
    MachineModelEvidence,
    MachineModelMember,
    MachineModelName,
    MachineModelPending,
)
from app.schemas.model_parts import Create
from app.services import model_parts_catalog as catalog
from app.services.model_parts_commands import (
    compact,
    create_model,
    original_snapshot,
    require_model,
)


def rename(db, body):
    model = require_model(db, body.modelId)
    primary = db.scalars(
        select(MachineModelName).where(
            MachineModelName.model_id == model.id,
            MachineModelName.is_primary.is_(True),
        )
    ).one()
    key = compact(body.name)
    if not key or len((primary.brand_key + key).encode()) > 2048:
        raise HTTPException(422, "规范化后的名称为空或过长")
    alias = db.scalar(
        select(MachineModelName).where(
            MachineModelName.brand_key == primary.brand_key,
            MachineModelName.name_key == key,
        )
    )
    if alias and alias.model_id != model.id:
        raise HTTPException(409, "该品牌下已有同名机型或搜索别名")
    before = {"name": model.name}
    changed = model.name != body.name
    if alias is None:
        alias = MachineModelName(
            model_id=model.id, brand_key=primary.brand_key, name_key=key
        )
        db.add(alias)
    primary.is_primary = False
    alias.name = model.name = body.name
    alias.is_primary = True
    return {"modelId": str(model.id)}, changed, before


def archive(db, body):
    model = db.get(MachineModel, int(body.modelId))
    if model is None:
        raise HTTPException(404, "机型不存在，请刷新目录")
    if model.merged_into_id is not None:
        raise HTTPException(409, "该池已并入其他池，请在目标池维护")
    archived = model.archived_at is not None
    wanted = body.action == "archive"
    if wanted != archived:
        model.archived_at = datetime.now(UTC) if wanted else None
    return {"modelId": str(model.id)}, archived != wanted, {"archived": archived}


def check_destination(db, src, destination_id):
    dest = require_model(db, destination_id)
    if dest.id == src.id:
        raise HTTPException(422, "请选择另一个目标池")
    return dest


def selected_groups(db, model_id, items):
    selected = {int(item.partId) for item in items} if items is not None else None
    groups = catalog.member_groups(db, model_id, selected=selected)
    if items is None:
        return [origins for origins in groups.values()]
    result = []
    for item in items:
        pid = int(item.partId)
        origins = groups.get((model_id, pid))
        if (
            not origins
            or catalog.membership_version(
                model_id, pid, (row.part_id for row in origins)
            )
            != item.expectedMembershipVersion
        ):
            raise HTTPException(409, "归属或主库身份已变更，请刷新后重新选择")
        result.append(origins)
    return result


def evidence_key(detail):
    return (
        tuple(detail["rawPns"]),
        detail["position"],
        detail["condition"],
        detail["source"],
        detail["status"],
    )


class DestinationMembers:
    """整批只加载一次目标资料，按原始身份合并，绝不覆盖已有证据。"""

    def __init__(self, db, model_id):
        self.db = db
        self.model_id = model_id
        self.stored = catalog.stored_evidence(db, model_id)
        self.members = {
            r.part_id: r
            for r in db.scalars(
                select(MachineModelMember).where(
                    MachineModelMember.model_id == model_id
                )
            )
        }
        self.done = {}
        self.before = []
        self.new_members = 0
        self.added_evidence = []
        self.changed = False

    def add_evidence(self, pid, detail):
        key = evidence_key(detail)
        if key not in self.done[pid]:
            self.done[pid].add(key)
            self.added_evidence.append(
                MachineModelEvidence(
                    model_id=self.model_id,
                    part_id=pid,
                    raw_pns=detail["rawPns"],
                    position=detail["position"],
                    condition=detail["condition"],
                    source=detail["source"],
                    status=detail["status"],
                )
            )
            self.changed = True

    def add(self, source):
        pid = int(source["partId"])
        member = self.members.get(pid)
        if member is None:
            member = MachineModelMember(
                model_id=self.model_id,
                part_id=pid,
                raw_pns=source["rawPns"],
                position=source["position"],
                condition=source["condition"],
                source=source["source"],
                quantity=source["quantity"],
                quantity_needs_review=source.get("quantityNeedsReview", False),
                note=source["note"],
            )
            self.db.add(member)
            self.members[pid] = member
            self.done[pid] = set()
            self.new_members += 1
            self.changed = True
        else:
            if pid not in self.done:
                current = original_snapshot(member, self.stored)
                self.before.append(current)
                self.done[pid] = {
                    evidence_key(d) for d in self.stored.get((self.model_id, pid), [])
                }
                for detail in current["evidence"]:
                    self.add_evidence(pid, detail)
            count = source["quantity"]
            conflicting = (
                member.quantity is not None
                and count is not None
                and member.quantity != count
            )
            if source.get("quantityNeedsReview") or conflicting:
                if not member.quantity_needs_review:
                    member.quantity_needs_review = True
                    member.quantity = None
                    self.changed = True
            elif (
                not member.quantity_needs_review
                and member.quantity is None
                and count is not None
            ):
                member.quantity = count
                self.changed = True
            if (
                source["note"]
                and source["note"] != member.note
                and source["note"] not in (member.note or "").split("\n")
            ):
                member.note = "\n".join(filter(None, (member.note, source["note"])))
                self.changed = True
        for detail in source["evidence"]:
            self.add_evidence(pid, detail)

    def save(self):
        self.db.flush()
        self.db.add_all(self.added_evidence)


def copy_to_review(db, src, dest, snapshots):
    ids = {int(item["partId"]) for item in snapshots}
    current = catalog.canonical_ids(db, ids)
    names = dict(
        db.execute(
            select(DimPart.id, DimPart.pn_std).where(
                DimPart.id.in_(set(current.values()))
            )
        ).all()
    )
    for item in snapshots:
        pid = current[int(item["partId"])]
        raw = names[pid]
        db.add(
            MachineModelPending(
                model_id=dest.id,
                raw_key=catalog.key(raw),
                raw_pn=raw,
                position=item["position"],
                condition=item["condition"],
                source=f"从机型池「{src.name}」复制，请核对适用性",
                reason="ambiguous",
                candidate_ids=[pid],
                copied_member=item,
            )
        )


def accept_copied_member(db, row, selected_part_id, review_source, before):
    target = DestinationMembers(db, row.model_id)
    snapshot = {
        **row.copied_member,
        "partId": str(selected_part_id),
        "evidence": [
            {**detail, "source": catalog.joined(detail["source"], review_source)}
            for detail in row.copied_member["evidence"]
        ],
    }
    target.add(snapshot)
    target.save()
    before.update({"copiedMember": row.copied_member, "members": target.before})
    db.delete(row)
    return {"added": target.new_members}, True, before


def adjust(db, body):
    src = require_model(db, body.modelId)
    whole = body.action == "merge"
    groups = selected_groups(db, src.id, None if whole else body.items)
    stored = catalog.stored_evidence(db, src.id)
    rows = [row for group in groups for row in group]
    snapshots = [original_snapshot(row, stored) for row in rows]
    before = {"members": snapshots}
    if body.action == "transfer" and body.mode == "remove":
        for row in rows:
            db.delete(row)
        return {"modelId": str(src.id), "removed": len(groups)}, True, before
    if body.action in ("copy", "split"):
        new, _, _ = create_model(
            db,
            Create(
                requestId=body.requestId,
                expectedRevision=body.expectedRevision,
                action="create",
                brand=body.brand,
                name=body.name,
            ),
        )
        dest = db.get(MachineModel, int(new["modelId"]))
    else:
        dest = check_destination(db, src, body.targetModelId)
    if body.action == "copy":
        copy_to_review(db, src, dest, snapshots)
        return {"modelId": str(dest.id), "pending": len(snapshots)}, True, before
    target = DestinationMembers(db, dest.id)
    for item in snapshots:
        target.add(item)
    target.save()
    before["targetMembers"] = target.before
    changed = target.changed
    if whole:
        # Merged archives retain original evidence and pending rows for audit. The target
        # receives distinct pending records even where the same raw number has other origins.
        pending = db.scalars(
            select(MachineModelPending).where(MachineModelPending.model_id == src.id)
        ).all()
        before["pendingIds"] = [str(row.id) for row in pending]
        for row in pending:
            db.add(
                MachineModelPending(
                    model_id=dest.id,
                    raw_key=row.raw_key,
                    raw_pn=row.raw_pn,
                    position=row.position,
                    condition=row.condition,
                    source=row.source,
                    reason=row.reason,
                    candidate_ids=row.candidate_ids,
                    copied_member=row.copied_member,
                )
            )
        src.merged_into_id = dest.id
        src.archived_at = datetime.now(UTC)
        changed = True
    elif (body.action == "transfer" and body.mode == "move") or (
        body.action == "split" and not body.keepSource
    ):
        for row in rows:
            db.delete(row)
        changed = True
    return (
        {"modelId": str(dest.id), "added": target.new_members},
        changed or body.action == "split",
        before,
    )


def group_members(db, body):
    model = require_model(db, body.modelId)
    selected = selected_groups(db, model.id, body.items)
    before = []
    for origins in selected:
        for row in origins:
            if row.group_name != body.groupName:
                before.append({"partId": str(row.part_id), "groupName": row.group_name})
                row.group_name = body.groupName
    return {"modelId": str(model.id)}, bool(before), {"members": before}


def edit_evidence(db, model_id, origins, proposed):
    persisted = db.scalars(
        select(MachineModelEvidence)
        .where(
            MachineModelEvidence.model_id == model_id,
            MachineModelEvidence.part_id.in_([row.part_id for row in origins]),
        )
        .order_by(MachineModelEvidence.id)
    )
    by_origin = {}
    for row in persisted:
        by_origin.setdefault(row.part_id, []).append(row)
    current = [
        (origin, row)
        for origin in origins
        for row in by_origin.get(origin.part_id, [None])
    ]
    if len(current) != len(proposed):
        raise HTTPException(409, "证据条数已变化，请刷新后逐条核对")
    changed = False
    for (origin, evidence), edited in zip(current, proposed):
        old = evidence or origin
        status = evidence.status if evidence else "needs_review"
        if (old.raw_pns, old.source, status) != (
            edited.rawPns,
            edited.source,
            edited.status,
        ):
            raise HTTPException(409, "证据原号、来源或核对状态已变化，请刷新后重新选择")
        if (old.position, old.condition) == (edited.position, edited.condition):
            continue
        if evidence is None:
            evidence = MachineModelEvidence(
                model_id=model_id,
                part_id=origin.part_id,
                source=origin.source,
                raw_pns=origin.raw_pns,
                status=status,
            )
            db.add(evidence)
        evidence.position = edited.position
        evidence.condition = edited.condition
        changed = True
    return changed


def annotate(db, body):
    src = require_model(db, body.modelId)
    (origins,) = selected_groups(db, src.id, [body])
    stored = catalog.stored_evidence(db, src.id)
    before = {"members": [original_snapshot(row, stored) for row in origins]}
    # UI sends the displayed aggregate. Updating a note or position must not overwrite
    # constituent counts (or split notes) that differ after a master PN merge.
    displayed = catalog.member_annotations(origins)
    change_qty = body.quantity != displayed["quantity"]
    change_note = "note" in body.model_fields_set and body.note != displayed["note"]
    changed = change_qty or change_note
    if body.evidence is not None:
        changed = edit_evidence(db, src.id, origins, body.evidence) or changed
    for row in origins:
        if change_qty:
            row.quantity = body.quantity
            row.quantity_needs_review = False
        if change_note:
            row.note = body.note
    return {"modelId": str(src.id)}, changed, before


MANAGEMENT_COMMANDS = {
    "rename": rename,
    "archive": archive,
    "restore": archive,
    "merge": adjust,
    "copy": adjust,
    "split": adjust,
    "transfer": adjust,
    "group": group_members,
    "annotate": annotate,
}
