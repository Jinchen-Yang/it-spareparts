"""D-0076 机型归属的逐条适用明细，保留 v1 摘要。"""

import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import groupby
from typing import NamedTuple

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e27a94d6b318"
down_revision = "d76c5d2b9e04"
branch_labels = None
depends_on = None


class Claim(NamedTuple):
    raw_pns: tuple[str, ...]
    position: str
    condition: str
    source: str


def _join(*values):
    # v1 的写法仅用于向前核对摘要，原文里的分隔符不能反向拆解。
    return " / ".join(dict.fromkeys(value for value in values if value))


def _raw_key(value):
    edge_space = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
    return unicodedata.normalize("NFKC", value).strip(edge_space).lower()


def _claim(row, raw_pns):
    return Claim(tuple(raw_pns), row.get("position", ""), row.get("condition", ""), row.get("source", ""))


def _fold(before, addition):
    if before is None:
        return addition
    raws = before.raw_pns
    if _raw_key(addition.raw_pns[0]) not in {_raw_key(raw) for raw in raws}:
        raws += addition.raw_pns
    return Claim(raws, _join(before.position, addition.position), _join(before.condition, addition.condition),
                 _join(before.source, addition.source))


@dataclass
class History:
    """只记录这个原始归属在最近一次移出之后的回执。"""

    imported: set[Claim] = field(default_factory=set)
    initial_raw: str | None = None
    summary: Claim | None = None
    entries: list[tuple[Claim, str]] = field(default_factory=list)

    def has_raw(self, raw):
        if self.summary is not None:
            return any(_raw_key(value) == raw for value in self.summary.raw_pns)
        return self.initial_raw == raw

    def evidence_for(self, snapshot):
        if self.summary == snapshot:
            return self.entries.copy()
        # 旧摘要本身无法证明部位、配置与来源曾在同一条采纳记录中出现。
        return [(snapshot, "confirmed" if snapshot in self.imported else "needs_review")]

    def resolve(self, before, addition):
        self.entries = self.evidence_for(before) if before is not None else []
        if (addition, "confirmed") not in self.entries:
            self.entries.append((addition, "confirmed"))
        self.summary = _fold(before, addition)
        self.imported.clear()


def _raw_owners(conn):
    # v1 核定只会追加原号；每代成员的末份原号清单在现表或移出前的快照中。
    rows = conn.execute(sa.text("""
        SELECT model_id, part_id, raw_pns FROM machine_model_member
        UNION ALL
        SELECT (m->>'modelId')::int, (m->>'partId')::int, m->'rawPns'
        FROM machine_model_command
        CROSS JOIN LATERAL jsonb_array_elements(before->'members') m
        WHERE action = 'remove'
    """))
    owners = defaultdict(set)
    for mid, pid, raws in rows:
        for value in raws:
            owners[mid, _raw_key(value)].add(pid)
    return owners


def _record_import(histories, waiting, owners, command, result):
    if not (result.get("added") or result.get("pending")):
        return
    mid = int(command["modelId"])
    candidates = defaultdict(dict)
    possible_pending = set()
    uncertain_targets = set()
    all_added = result["added"] == len(command["rows"]) and result["pending"] == result["skipped"] == 0
    for row in command["rows"]:
        decision = row.get("reviewDecision", "确认纳入")
        if row.get("ignore") or decision not in ("确认纳入", None):
            continue
        raw = _raw_key(row["rawPn"])
        if not raw or (mid, raw) in waiting:
            continue
        ids = {int(value) for value in row["candidateIds"]}
        selected = int(row["partId"]) if row.get("partId") else None
        raw_owners = owners.get((mid, raw), frozenset())
        if selected is None and any(
            (mid, pid) in histories and histories[mid, pid].has_raw(raw) for pid in raw_owners
        ):
            continue
        if selected is not None and selected not in ids:
            continue  # 旧命令成功提交，只可能在校验所选候选之前已跳过本行。
        target = selected
        if target is None and len(ids) == 1:
            target = next(iter(ids))
        if target is None:
            possible_pending.add((mid, raw))
            continue
        if (mid, target) in histories:
            continue
        if decision is None and not all_added:
            # 旧序列化曾将默认值写为 null，混合回执不能判断此行是否实际采纳。
            uncertain_targets.add(target)
        choices = candidates[target]
        if (raw, True) not in choices:
            # 只有另一原始成员可能占用同一原号时，先自动后显式才可能取第二行。
            # 先显式则一定优先；同一原号的等待状态对两种选择一致。
            choice = (raw, selected is not None and bool(raw_owners - {target}))
            choices.setdefault(choice, _claim(row, [row["rawPn"]]))
    if len(possible_pending) == result["pending"]:
        waiting.update(possible_pending)
    # v1 每个目标最多新增一次，已知存在的原始成员不可能重复新增。若新增数
    # 小于剩余目标数，回执不能证明各目标的接纳情况，只用保存的成员快照兜底。
    if len(candidates) == result["added"]:
        for part_id, choices in candidates.items():
            by_raw = defaultdict(set)
            for claim in choices.values():
                by_raw[claim.raw_pns].add(claim)
            # 生成时的原号保留在成员快照中。若同一原文的自动/显式选择仍有多种
            # 可能，不能借其中任一行替整条旧摘要作证。
            forms = {claim for group in by_raw.values() if len(group) == 1 for claim in group}
            raw_keys = {raw for raw, _ in choices}
            histories[mid, part_id] = History(
                imported=forms if part_id not in uncertain_targets else set(),
                initial_raw=next(iter(raw_keys)) if len(raw_keys) == 1 else None,
            )


def _recover_members(conn):
    histories = {}
    waiting = set()
    owners = _raw_owners(conn)
    receipts = conn.execute(sa.text(
        "SELECT action, command, before, result FROM machine_model_command "
        "WHERE action IN ('import', 'resolve', 'remove') ORDER BY revision, created_at, request_id"
    )).mappings()
    for record in receipts:
        action, body, before = record["action"], record["command"], record["before"]
        if action == "import":
            _record_import(histories, waiting, owners, body, record["result"])
        elif action == "remove":
            # 一次移出合并后的规范料号，可能实际删除多个原始成员。
            for member in before["members"]:
                histories.pop((int(member["modelId"]), int(member["partId"])), None)
        else:
            pending = before["pending"]
            waiting.discard((int(pending["modelId"]), _raw_key(pending["rawPn"])))
            key = int(pending["modelId"]), int(body["partId"])
            old = before.get("member")
            addition = _claim(pending, [pending["rawPn"]])._replace(source=_join(pending["source"], body["source"]))
            histories.setdefault(key, History()).resolve(_claim(old, old["rawPns"]) if old else None, addition)

    members = conn.execute(sa.text(
        "SELECT model_id, part_id, raw_pns, position, condition, source FROM machine_model_member "
        "ORDER BY model_id, part_id"
    )).mappings()
    for member in members:
        key = member["model_id"], member["part_id"]
        yield key, histories.get(key, History()).evidence_for(_claim(member, member["raw_pns"]))


def _lock_writes(conn):
    # 与 v1、v2 命令共用次序，先取业务锁，然后取得表锁。
    conn.execute(sa.text("SELECT pg_advisory_xact_lock(:namespace, 76)"), {"namespace": 0x4D504F4F})


def upgrade() -> None:
    conn = op.get_bind()
    _lock_writes(conn)
    evidence = op.create_table(
        "machine_model_evidence",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.Column("part_id", sa.Integer(), nullable=False),
        sa.Column("raw_pns", JSONB(), nullable=False),
        sa.Column("position", sa.Text(), nullable=False),
        sa.Column("condition", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="confirmed"),
        sa.ForeignKeyConstraint(
            ("model_id", "part_id"), ("machine_model_member.model_id", "machine_model_member.part_id"),
            name="fk_machine_model_evidence_member", ondelete="CASCADE",
        ),
        sa.CheckConstraint("status IN ('confirmed', 'needs_review')", name="ck_machine_model_evidence_status"),
        sa.CheckConstraint("jsonb_typeof(raw_pns) = 'array'", name="ck_machine_model_evidence_raw_pns"),
    )
    op.create_index("ix_machine_model_evidence_member", "machine_model_evidence", ["model_id", "part_id"])
    batch = []
    for (model_id, part_id), entries in _recover_members(conn):
        for claim, status in entries:
            batch.append(dict(model_id=model_id, part_id=part_id, status=status, **claim._asdict()))
        if len(batch) >= 500:
            conn.execute(evidence.insert(), batch)
            batch.clear()
    if batch:
        conn.execute(evidence.insert(), batch)


def downgrade() -> None:
    conn = op.get_bind()
    _lock_writes(conn)
    stored = conn.execute(sa.text(
        "SELECT * FROM machine_model_evidence ORDER BY model_id, part_id, id"
    )).mappings()
    groups = groupby(stored, key=lambda row: (row["model_id"], row["part_id"]))
    current_key, rows = next(groups, (None, ()))
    for key, recoverable in _recover_members(conn):
        if key != current_key:
            continue
        actual = Counter((_claim(row, row["raw_pns"]), row["status"]) for row in rows)
        if actual != Counter(recoverable):
            raise RuntimeError("旧版摘要和回执不能重建现有机型适用明细，降级已取消。可保留表结构回退应用。")
        current_key, rows = next(groups, (None, ()))
    op.drop_table("machine_model_evidence")
