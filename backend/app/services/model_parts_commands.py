"""单库、单次提交的机型清单命令。命令回执与归属在同一事务落账。"""

import hashlib
import json
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app import permissions
from app.models.dimensions import DimPart
from app.models.model_parts import (
    MachineModel,
    MachineModelCommand,
    MachineModelEvidence,
    MachineModelMember,
    MachineModelName,
    MachineModelPending,
)
from app.models.system import SysUser
from app.schemas.model_parts import Create, Import, Remove, Resolve
from app.services import model_parts_catalog as catalog


def compact(value):
    return "".join(catalog.key(value).split())


def create_model(db: Session, body: Create):
    brand_key = compact(body.brand)
    if brand_key in {"h3c", "华三", "新华三"}:
        brand_key = "h3c"
    names = {}
    for value in [body.name, *body.aliases]:
        names.setdefault(compact(value), value)
    if any(len((brand_key + name).encode()) > 2048 for name in names):
        raise HTTPException(422, "规范化后的品牌或机型名称过长")
    existing = db.scalar(
        select(MachineModelName).where(
            MachineModelName.brand_key == brand_key, MachineModelName.name_key.in_(names)
        )
    )
    if existing:
        raise HTTPException(409, "该品牌下已有同名机型或搜索别名")
    model = MachineModel(brand=body.brand, name=body.name)
    db.add(model)
    db.flush()
    db.add_all(
        MachineModelName(
            model_id=model.id, brand_key=brand_key, name_key=key, name=name, is_primary=name == body.name
        )
        for key, name in names.items()
    )
    return {"modelId": str(model.id)}, True, {}


def original_snapshot(member, stored):
    return {
        "modelId": str(member.model_id),
        "partId": str(member.part_id),
        "rawPns": list(member.raw_pns),
        "quantity": member.quantity,
        "quantityNeedsReview": member.quantity_needs_review,
        "note": member.note,
        "groupName": member.group_name,
        "position": member.position,
        "condition": member.condition,
        "source": member.source,
        "evidence": catalog.origin_evidence(member, stored),
    }


class MembershipEditor:
    """一次机型写事务。按当前规范身份去重，按实际确认的原始身份落证据。"""

    def __init__(self, db: Session, model_id: int):
        self.db = db
        self.model_id = model_id
        groups = catalog.member_groups(db, model_id)
        self.stored = catalog.stored_evidence(db, model_id)
        self.origin_ids_by_target = {
            target: {member.part_id for member in members} for (_, target), members in groups.items()
        }
        self.origins = {r.part_id: r for rows in groups.values() for r in rows}
        self.known_raws = set()
        self.confirmed_origins = defaultdict(set)
        for member in self.origins.values():
            for detail in catalog.origin_evidence(member, self.stored):
                for original in detail["rawPns"]:
                    raw = catalog.key(original)
                    self.known_raws.add(raw)
                    if detail["status"] == "confirmed":
                        identity = (raw, detail["position"], detail["condition"], detail["source"])
                        self.confirmed_origins[identity].add(member.part_id)
        self.new_evidence = []
        self.before = {}
        self.added = 0
        self.evidence_added = 0

    def already_recorded(self, raw: str, position: str, condition: str, source: str) -> bool:
        if not any((position, condition, source)):
            return raw in self.known_raws
        return (raw, position, condition, source) in self.confirmed_origins

    def confirm(
        self, part_id: int, raw_pn: str, position: str, condition: str, source: str, *, require_origin=False
    ):
        raw_key = catalog.key(raw_pn)
        identity = (raw_key, position, condition, source)
        confirmed_origins = self.confirmed_origins.get(identity, ())
        origins = self.origin_ids_by_target.setdefault(part_id, set())
        if part_id in confirmed_origins:
            return
        if (
            not require_origin
            and origins
            and (not any((position, condition, source)) or not origins.isdisjoint(confirmed_origins))
        ):
            return
        fields = {
            "model_id": self.model_id,
            "part_id": part_id,
            "raw_pns": [raw_pn],
            "position": position,
            "condition": condition,
            "source": source,
        }
        member = self.origins.get(part_id)
        if part_id not in origins:
            self.db.add(MachineModelMember(**fields))
        elif member is not None and part_id not in self.before:
            self.before[part_id] = original_snapshot(member, self.stored)
            if (self.model_id, part_id) not in self.stored:
                # 首次补录期间也保留只有旧行、尚无证据明细的原文。
                self.new_evidence.append(
                    MachineModelEvidence(
                        model_id=self.model_id,
                        part_id=part_id,
                        raw_pns=member.raw_pns,
                        position=member.position,
                        condition=member.condition,
                        source=member.source,
                        status="needs_review",
                    )
                )
        self.new_evidence.append(MachineModelEvidence(**fields, status="confirmed"))
        self.confirmed_origins[identity].add(part_id)
        self.known_raws.add(raw_key)
        if origins:
            self.evidence_added += 1
        else:
            self.added += 1
        origins.add(part_id)

    def save(self) -> dict:
        if self.new_evidence:
            # 复合外键要求归属先存在，包括同一批内才建好的原始归属。
            self.db.flush()
            self.db.add_all(self.new_evidence)
        counts = {"added": self.added}
        if self.evidence_added:
            counts["evidenceAdded"] = self.evidence_added
        return counts


def require_model(db, model_id):
    model = db.get(MachineModel, int(model_id))
    if model is None:
        raise HTTPException(404, "机型不存在，请刷新目录")

    if model.archived_at is not None:
        raise HTTPException(409, "机型已归档或合并，请刷新目录")
    return model


def import_rows(db, body: Import):
    mid = int(body.modelId)
    require_model(db, mid)
    members = MembershipEditor(db, mid)
    existing_pending = set(
        db.scalars(select(MachineModelPending.raw_key).where(MachineModelPending.model_id == mid))
    )
    new_pending = set()
    active = [
        row
        for row in body.rows
        if not row.ignore
        and catalog.key(row.rawPn)
        and ("reviewDecision" not in row.model_fields_set or row.reviewDecision == "确认纳入")
    ]
    matches = catalog.lookup(db, [row.rawPn for row in active])
    for row in active:
        raw = catalog.key(row.rawPn)
        if len(raw.encode()) > 2048:
            raise HTTPException(422, f"第 {row.line} 行规范化后的原号过长")
        options = matches[raw]
        if {int(i) for i in row.candidateIds} != options:
            raise HTTPException(409, f"第 {row.line} 行的档案候选已变更，请重新预览")
        selected = int(row.partId) if row.partId else None
        if selected is not None and selected not in options:
            raise HTTPException(422, f"第 {row.line} 行所选 PN 不在经过核对的候选中")
        if raw in existing_pending:
            continue
        target = selected
        if target is None and len(options) == 1:
            target = next(iter(options))
        if target is None:
            # 现场号只在本机型按原文去重，新增的部位、配置或来源仍交员工选档。
            if raw in new_pending or members.already_recorded(raw, row.position, row.condition, row.source):
                continue
            db.add(
                MachineModelPending(
                    model_id=mid,
                    position=row.position,
                    condition=row.condition,
                    source=row.source,
                    raw_key=raw,
                    raw_pn=row.rawPn,
                    candidate_ids=sorted(options),
                    reason="ambiguous" if options else "unknown",
                )
            )
            new_pending.add(raw)
        else:
            members.confirm(target, row.rawPn, row.position, row.condition, row.source)
    counts = members.save()
    pending = len(new_pending)
    before = {"affectedParts": sorted({str(detail.part_id) for detail in members.new_evidence})}
    if members.before:
        before["members"] = list(members.before.values())
    changed = members.added + members.evidence_added + pending
    return (
        {**counts, "pending": pending, "skipped": len(body.rows) - changed},
        bool(changed),
        before,
    )


def resolve_pending(db, body: Resolve):
    row = db.get(MachineModelPending, int(body.pendingId))
    if row is None:
        raise HTTPException(409, "待核记录已处理，请刷新")
    require_model(db, row.model_id)
    if body.expectedCandidateIds is None:
        raise HTTPException(409, "缺少核对时的候选清单，请刷新页面并重新核对")
    allowed = catalog.pending_choices(db, [row])[row.id]
    if allowed != {int(pid) for pid in body.expectedCandidateIds}:
        raise HTTPException(409, "待核原号的档案候选已变更，请刷新后重新核对")
    part_id = int(body.partId)
    if allowed and part_id not in allowed:
        raise HTTPException(409, "请从当前匹配的备件档案中核对")
    # 无候选时，人工指定的 PN 不在匹配查询的锁定范围内。核实身份并持锁到归属提交。
    status = db.scalar(
        select(DimPart.status)
        .where(DimPart.id == part_id)
        .with_for_update(read=True, nowait=True)
    )
    if status != "active":
        raise HTTPException(409, "所选备件档案已变更，请重新核对")
    before = {"pending": catalog.pending_view(row, row.candidate_ids)}
    # 人工核对明确指向所选规范身份。即使另一条旧归属已合并到它，新增证据
    # 也要挂当前 ID；将来撤销主库合并时，两次独立确认各自保留。
    if row.copied_member:
        from app.services.model_pool_operations import accept_copied_member

        return accept_copied_member(db, row, part_id, body.source, before)
    members = MembershipEditor(db, row.model_id)
    members.confirm(
        part_id,
        row.raw_pn,
        row.position,
        row.condition,
        catalog.joined(row.source, body.source),
        require_origin=True,
    )
    counts = members.save()
    if part_id in members.before:
        before["member"] = members.before[part_id]
    db.delete(row)
    return counts, True, before


def remove_member(db, body: Remove):
    require_model(db, body.modelId)
    target = int(body.partId)
    mid = int(body.modelId)
    rows = catalog.member_groups(db, mid, selected={target}).get((mid, target), ())
    if (
        not rows
        or catalog.membership_version(int(body.modelId), target, (row.part_id for row in rows))
        != body.expectedMembershipVersion
    ):
        raise HTTPException(409, "归属或主库身份已变更，请刷新清单后重新确认")
    stored = catalog.stored_evidence(db, mid)
    before = {"members": [original_snapshot(row, stored) for row in rows]}
    for row in rows:
        db.delete(row)
    return {}, True, before


def can_edit(db: Session, actor: str, token_version: int, *, lock: bool = False) -> bool:
    query = select(SysUser).where(
        SysUser.username == actor, SysUser.is_active.is_(True), SysUser.deleted_at.is_(None)
    )
    if lock:
        # 排队期间权限可能被收回。重新加载，持共享锁直到归属和回执一起提交。
        query = query.with_for_update(read=True, nowait=True).execution_options(populate_existing=True)
    user = db.scalar(query)
    if user is None or token_version != (user.token_version or 0):
        return False
    actual = permissions.runtime_safe(permissions.effective_for_user(user))
    return all(
        permissions.page_permission_allowed(role=user.role, permission_map=actual, page_key=required)
        for required in ("page_parts", "page_master_data")
    )


def execute(db: Session, actor: str, body, *, token_version: int) -> dict:
    # 目录共用一个修订号。只在写事务串行，读者仍用不加锁的快照。
    try:
        db.execute(text("SET LOCAL lock_timeout = '1000ms'"))
        db.execute(select(func.pg_advisory_xact_lock(0x4D504F4F, 76)))
        if not can_edit(db, actor, token_version, lock=True):
            raise HTTPException(403, "账号或维护权限已变化，请重新登录并核对清单")
        return _apply_locked(db, actor, body)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) not in {"55P03", "40P01"}:
            raise
        db.rollback()
        raise HTTPException(423, "机型备件池或相关档案正在更新，暂时无法确认保存结果，请稍后重试") from exc


def _apply_locked(db: Session, actor: str, body) -> dict:
    # 表中明确提供空的核对结论，与未提供该列的普通 PN 清单具有不同语义。
    payload = body.model_dump(mode="json", exclude_unset=True)
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    receipt = db.get(MachineModelCommand, body.requestId)
    if receipt:
        if receipt.actor != actor or receipt.fingerprint != fingerprint:
            raise HTTPException(409, "该请求编号已用于其他操作，请重新预览")
        result = dict(receipt.result)
        db.rollback()  # 回执重放没有新写入，立即释放目录和账号锁。
        return result
    old = catalog.revision(db)
    if old != body.expectedRevision:
        if body.action == "group":
            raise HTTPException(409, "机型目录已变更，请关闭弹窗，刷新清单后重新选择。")
        raise HTTPException(409, "机型目录已变更，请刷新后重新预览")
    from app.services.model_pool_operations import MANAGEMENT_COMMANDS

    # Master-data merges do not take the directory revision lock. Lock only inspected identities.
    db.info["model_parts_lock_identities"] = True
    handlers = {
        **MANAGEMENT_COMMANDS,
        "create": create_model,
        "import": import_rows,
        "resolve": resolve_pending,
        "remove": remove_member,
    }
    fields, changed, before = handlers[body.action](db, body)
    new = old + int(changed)
    result = {"revision": new, **fields}
    db.add(
        MachineModelCommand(
            request_id=body.requestId,
            actor=actor,
            revision=new,
            fingerprint=fingerprint,
            action=body.action,
            command=payload,
            before=before,
            result=result,
        )
    )
    db.commit()
    return result
