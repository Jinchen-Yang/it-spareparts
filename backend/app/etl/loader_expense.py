"""费用明细导入，含作废预演复核、遗留身份接管和项目归因。"""
from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.etl import expense_void
from app.etl.loader_common import (
    ImportIntegrityError,
    WorkbookInvalidationConflictError,
    _audit_overwrites,
    _jsonable,
    _log,
    _upsert_facts,
)
from app.etl.transform import SOFT_ERROR_TYPES, TransformResult
from app.models.maintenance import FMaintenanceOrder, FProjectExpense, MaintenanceContractWorkbookState
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_project_operations as _project_ops

# 可更新字段（upsert 修复模式）：排除幂等主键 raw_line_id
_EXPENSE_UPD = ["bxd_no", "line_no", "data_status", "expense_date", "person",
                "expense_type", "fee_category", "reason", "linked_sales_order_no",
                "amount", "amount_ex_tax", "amount_inc_tax", "tax_basis",
                "tax_rate_used", "import_batch_id"]


def _invalidate_expense_snapshot_state(
    session: Session,
    *,
    contracts: set[str],
    batch_id: int,
    operated_by: str | None,
) -> None:
    """普通报销导入改变事实后，使旧“费用全量快照”声明立即失效。"""
    if not contracts:
        return
    rows = [
        {
            "contract_no": contract,
            "revision": 1,
            "expense_snapshot_complete": False,
            "last_import_batch_id": batch_id,
            "updated_by": operated_by,
        }
        for contract in sorted(contracts)
    ]
    stmt = pg_insert(MaintenanceContractWorkbookState).values(rows)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                MaintenanceContractWorkbookState.contract_no,
            ],
            set_={
                "revision":
                    MaintenanceContractWorkbookState.revision + 1,
                "expense_snapshot_complete": False,
                "last_import_batch_id": batch_id,
                "updated_by": operated_by,
                "updated_at": func.now(),
            },
        ),
    )


def _void_raw_expense_row(session: Session, row, *, batch_id: int, operated_by: str | None,
                          table: str, changed_raw_ids: set, extra_after: dict | None = None) -> bool:
    """把一条事实行软作废并写审计（无条件写，不受 audit_overwrites 开关影响——这是
    身份层面的改动，必须留痕）。已作废的不重复处理。返回是否真的改了。"""
    if row is None or row.data_status in expense_void.VOID_STATUSES:
        return False
    before = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
    before["raw_line_id"] = row.raw_line_id
    row.data_status = "已作废"
    row.import_batch_id = batch_id
    after = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
    after["raw_line_id"] = row.raw_line_id
    after.update(extra_after or {})
    _audit_overwrites(session, "import_overwrite", table, [(row.id, before, after)],
                      operated_by, batch_id)
    changed_raw_ids.add(row.raw_line_id)
    return True


# 足以从审计本身重建被删归因（含全部 NOT NULL 列）
_ATTR_AUDIT_FIELDS = (
    "expense_id", "project_id", "project_contract_id", "raw_expense_line_id", "expense_ref",
    "expense_date", "applicant", "category", "expense_reason", "tax_basis", "amount_ex_tax",
    "amount_inc_tax", "tax_rate_used", "raw_status", "status_mapping_state",
    "normalized_status", "status_mapping_version", "ownership_mapping_state", "version",
)
_TAKEOVER_DIFF_FIELDS = ("amount_ex_tax", "amount_inc_tax", "expense_date", "fee_category",
                         "linked_sales_order_no", "person", "reason")


def _retire_legacy_expense_identity(session: Session, *, duplicate_attr, legacy_raw,
                                    successor, batch_id: int, operated_by: str | None,
                                    changed_raw_ids: set) -> tuple[str | None, bool, bool]:
    """键形态升级接管：旧归因让位（删除 + 项目事实审计），旧键事实行作废（导入覆盖审计）。

    调用方已按协议顺序持有归因行锁与旧键事实行锁。之后调用方照常 sync_attribution_from_raw
    为原生键建新归因。删除而不是置 void：uq_maintenance_project_expense_ref(project_id,
    expense_ref) 要求业务身份唯一，一条 void 的旧归因留着仍与新归因同 ref 撞在一起。

    审计记录接管前后的金额/日期/类别/合同/人员/事由差异：不设金额门槛（源端更正金额是
    合法场景，等额重排又能绕过门槛），但差异必须可事后复核。
    返回（旧键行合同串, 金额是否变化, 本次是否真的把旧键行置为作废）。
    """
    from app.services.maintenance_expense_integrity import expense_id_for

    before = {c: _jsonable(getattr(duplicate_attr, c)) for c in _ATTR_AUDIT_FIELDS}
    diff = {}
    if legacy_raw is not None:
        for c in _TAKEOVER_DIFF_FIELDS:
            old_v, new_v = getattr(legacy_raw, c, None), getattr(successor, c, None)
            if _jsonable(old_v) != _jsonable(new_v):
                diff[c] = {"legacy": _jsonable(old_v), "successor": _jsonable(new_v)}
    after = {"superseded_by": expense_id_for(successor.raw_line_id),
             "successor_raw_line_id": successor.raw_line_id, "diff": diff}
    _project_ops._fact_audit(
        session, project_id=duplicate_attr.project_id, entity_type="expense",
        entity_id=duplicate_attr.expense_id, action="supersede", before=before, after=after,
        reason=f"键形态升级接管·旧归因让位（batch {batch_id}）", operated_by=operated_by or "system",
    )
    session.delete(duplicate_attr)
    session.flush()               # 归因 DELETE 先落库，再动事实行（锁序协议）
    voided_here = _void_raw_expense_row(
        session, legacy_raw, batch_id=batch_id, operated_by=operated_by,
        table="f_project_expense(键形态升级接管·旧键行作废)", changed_raw_ids=changed_raw_ids,
        extra_after={"superseded_by": expense_id_for(successor.raw_line_id)},
    )
    session.flush()
    amount_changed = "amount_ex_tax" in diff or "amount_inc_tax" in diff
    return ((legacy_raw.linked_sales_order_no if legacy_raw is not None else None),
            amount_changed, voided_here)


def _load_expense(session: Session, result: TransformResult, batch_id: int,
                  mode: str = "skip", operated_by: str | None = None,
                  audit_overwrites: bool = False, expected_void_fingerprint: str | None = None) -> dict:
    """报销明细入库：单表平铺，按 raw_line_id 幂等（§16.3/§17.4）。

    不建商品/客户维度（费用行无 PN）。项目归集以“发生日命中的唯一历史合同”为
    权威；没有正式合同证据时只允许沿稳定 WBDD 挂靠留下 unmapped 待治理事实，绝不
    猜合同。skip=增量；upsert=本文件覆盖所含 XSDD：文件里消失的旧行软作废，保留
    raw/FK/审计链，不再物理删除。

    raw、canonical attribution、项目工作簿 revision 在同一事务完成；因此导入成功
    后卡片/工作区下一次请求立即读取新成本，任一步失败则整批回滚。
    """
    from app.models.maintenance_project import (
        MaintenanceProject,
        MaintenanceProjectContract,
    )
    from app.models.maintenance_project_operations import (
        MaintenanceProjectExpenseAttribution,
    )
    from app.services.maintenance_expense_integrity import (
        ExpenseIntegrityError,
        OwnershipConflictError,
        KEY_FAMILY_COMPOSITE,
        KEY_FAMILY_CONTENT,
        KEY_FAMILY_NATIVE,
        content_key_digest,
        duplicate_identity_verdict,
        expense_id_for,
        expense_ref_for,
        find_ownership_candidates,
        normalize_contract_no,
        raw_backed_key,
        raw_key_family,
        sync_attribution_from_raw,
    )

    upsert = (mode == "upsert")
    audit = (operated_by, batch_id) if (upsert and audit_overwrites) else None
    incoming_by_id = {
        str(line["raw_line_id"]): line
        for line in result.lines
        if line.get("raw_line_id")
    }
    # 删除侧的输入与判定只认 expense_void：预演与执行共用同一份规则，不存在第二份实现
    void_inputs = expense_void.plan_inputs(result, mode=mode)
    contracts = set(void_inputs.contracts)
    incoming_ids = sorted(incoming_by_id)
    existing_scope: dict[str, FProjectExpense] = {}
    if incoming_ids:
        existing_scope.update({
            row.raw_line_id: row
            for row in session.scalars(
                select(FProjectExpense).where(
                    FProjectExpense.raw_line_id.in_(incoming_ids)
                )
            )
        })
    scope_contracts = expense_void.scope_contracts(void_inputs)
    if scope_contracts:
        existing_scope.update({
            row.raw_line_id: row
            for row in session.scalars(
                select(FProjectExpense).where(
                    FProjectExpense.linked_sales_order_no.in_(scope_contracts)
                )
            )
        })
    affected_ids = sorted(set(incoming_ids) | set(existing_scope))
    # 预演承诺·第一次复核（无锁探针，便宜地中止）：作废候选集在这里就由 affected_ids
    # 定死，之后还有逐行锁与归属探测（客户形态实测约 45s、全程持全局导入锁），不该
    # 等到那之后才发现预演已失效。expected 为 None（直接调用 run_import）则不检查。
    if expected_void_fingerprint is not None:
        expense_void.assert_fingerprint(
            expense_void.classify(existing_scope, void_inputs), void_inputs,
            existing_scope, expected_void_fingerprint)
    affected_expense_ids = [expense_id_for(raw_id) for raw_id in affected_ids]
    existing_attributions = list(session.scalars(
        select(MaintenanceProjectExpenseAttribution).where(
            or_(
                MaintenanceProjectExpenseAttribution.raw_expense_line_id.in_(affected_ids),
                MaintenanceProjectExpenseAttribution.expense_id.in_(affected_expense_ids),
            )
        )
    )) if affected_ids else []
    existing_attr_by_raw = {
        (row.raw_expense_line_id or row.expense_id.removeprefix("bxd:")): row
        for row in existing_attributions
    }

    # WBDD fallback is project evidence only, never a contract mapping.  Build it
    # once using the same normalized XSDD identity as historical contract lookup.
    fallback_projects: dict[str, set[str]] = {}
    for linked_no, project_id in session.execute(
        select(
            FMaintenanceOrder.linked_sales_order_no,
            MaintenanceSourceOrderAssignment.project_id,
        )
        .join(
            MaintenanceSourceOrderAssignment,
            MaintenanceSourceOrderAssignment.source_order_id
            == FMaintenanceOrder.raw_order_id,
        )
        .where(
            MaintenanceSourceOrderAssignment.is_active.is_(True),
            FMaintenanceOrder.linked_sales_order_no.is_not(None),
        )
    ):
        key = normalize_contract_no(linked_no)
        if key:
            fallback_projects.setdefault(key, set()).add(project_id)

    def _candidate_project_ids(linked_no, expense_date) -> set[str]:
        if not linked_no or expense_date is None:
            return set()
        candidates = find_ownership_candidates(
            session,
            linked_sales_order_no=linked_no,
            expense_date=expense_date,
        )
        if candidates:
            return {candidate.project_id for candidate in candidates}
        return set(fallback_projects.get(normalize_contract_no(linked_no), ()))

    # Probe every possible old/new owner before facts.  Later revalidation rejects
    # a project that appeared outside this envelope instead of taking a late state
    # lock (which would invert the global state→project→contract→attribution→raw order).
    lock_project_ids = {row.project_id for row in existing_attributions}
    for raw_id in affected_ids:
        incoming = incoming_by_id.get(raw_id)
        existing = existing_scope.get(raw_id)
        linked_no = (
            incoming.get("linked_sales_order_no")
            if incoming is not None
            else existing.linked_sales_order_no if existing is not None else None
        )
        expense_date = (
            incoming.get("expense_date")
            if incoming is not None
            else existing.expense_date if existing is not None else None
        )
        lock_project_ids.update(_candidate_project_ids(linked_no, expense_date))
    states = _project_ops.lock_workbook_states(
        session, project_ids=lock_project_ids
    )
    for project_id in sorted(lock_project_ids):
        project = session.scalar(
            select(MaintenanceProject)
            .where(MaintenanceProject.project_id == project_id)
            .with_for_update()
        )
        if project is None:
            raise WorkbookInvalidationConflictError(
                "报销导入期间项目已不存在，整批未写入，请重试"
            )
    if lock_project_ids:
        list(session.scalars(
            select(MaintenanceProjectContract)
            .where(MaintenanceProjectContract.project_id.in_(sorted(lock_project_ids)))
            .order_by(MaintenanceProjectContract.project_contract_id)
            .with_for_update()
        ))
    for raw_id in affected_ids:
        session.execute(select(func.pg_advisory_xact_lock(
            func.hashtextextended(f"maintenance-expense-row:{raw_id}", 0)
        )))
    if affected_expense_ids:
        list(session.scalars(
            select(MaintenanceProjectExpenseAttribution)
            .where(MaintenanceProjectExpenseAttribution.expense_id.in_(affected_expense_ids))
            .order_by(MaintenanceProjectExpenseAttribution.expense_id)
            .with_for_update()
            # These entities were loaded during the pre-lock ownership probe.
            # A concurrent ledger apply may have committed while we waited for
            # state/advisory locks; overwrite the identity-map snapshot with the
            # row version that is actually locked.
            .execution_options(populate_existing=True)
        ))
    if affected_ids:
        list(session.scalars(
            select(FProjectExpense)
            .where(FProjectExpense.raw_line_id.in_(affected_ids))
            .order_by(FProjectExpense.raw_line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ))

    # Re-read after locks: an unlocked probe is never mutation authority.
    locked_existing = {
        row.raw_line_id: row
        for row in session.scalars(
            select(FProjectExpense).where(
                FProjectExpense.raw_line_id.in_(affected_ids)
            )
            .execution_options(populate_existing=True)
        )
    } if affected_ids else {}
    # 加锁重读之后、任何写入之前做判定；两道抑制（有行被排除 / 触及多合同）
    # 都在 expense_void.classify 里，这里只执行它给出的 void_ids。
    decision = expense_void.classify(locked_existing, void_inputs)
    # 预演承诺·第二次复核（加锁重读后，权威）：与令牌指纹不符 ⇒ 任何写入之前整批中止。
    expense_void.assert_fingerprint(decision, void_inputs, locked_existing,
                                    expected_void_fingerprint)
    void_fingerprint = expense_void.fingerprint(decision, void_inputs, locked_existing)
    replaced = len(locked_existing) if upsert else 0
    voided = 0
    void_protected = len(decision.protected_ids)   # 抑制形态下的 COUNT 在归因循环之后算（要排除身份接管作废的行）
    changed_raw_ids: set[str] = set()
    void_audits: list[tuple] = []
    for raw_id in decision.void_ids:
        row = locked_existing[raw_id]
        before = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
        row.data_status = "已作废"
        row.import_batch_id = batch_id
        changed_raw_ids.add(raw_id)
        voided += 1
        if audit:
            after = {c: _jsonable(getattr(row, c)) for c in _EXPENSE_UPD}
            void_audits.append((row.id, before, after))
    if audit and void_audits:
        _audit_overwrites(
            session,
            "import_overwrite",
            "f_project_expense(缺行作废)",
            void_audits,
            operated_by,
            batch_id,
        )
    rows = [{**ln, "import_batch_id": batch_id} for ln in result.lines]
    stats = _upsert_facts(session, FProjectExpense, rows, FProjectExpense.raw_line_id,
                          _EXPENSE_UPD if upsert else None, audit=audit,
                          track_changed=True)
    changed_raw_ids.update(stats["changed_keys"])

    session.flush()
    current_raw_by_id = {
        row.raw_line_id: row
        for row in session.scalars(
            select(FProjectExpense)
            .where(FProjectExpense.raw_line_id.in_(affected_ids))
            .order_by(FProjectExpense.raw_line_id)
            # _upsert_facts uses PostgreSQL Core INSERT .. ON CONFLICT and does
            # not synchronize ORM instances already present in the Session.
            # Without populate_existing, attribution sync mirrors the pre-upsert
            # amount/status and cards stay stale until a later import.
            .execution_options(populate_existing=True)
        )
    } if affected_ids else {}
    changed_project_ids: set[str] = set()
    attribution_counts: dict[str, dict[str, int]] = {}
    attributions_synced = 0
    attribution_duplicates_skipped = 0
    attribution_unowned_skipped = 0
    attribution_legacy_takeovers = 0
    attribution_legacy_skipped = 0
    attribution_legacy_unresolved = 0
    attribution_legacy_orphans_voided = 0
    takeovers_amount_changed = 0
    legacy_siblings_active = 0
    identity_voided_raw_ids: set[str] = set()   # 本批因键形态接管/跳过而作废的事实行
    identity_contracts: set[str] = set()        # 它们所属的合同串（字面不同也要失效快照）
    retired_raw_ids: set[str] = set()           # 已让位的旧键：循环再遇到直接跳过，不重复计数
    for raw_id in affected_ids:
        if raw_id in retired_raw_ids:
            continue
        raw = current_raw_by_id.get(raw_id)
        if raw is None:
            raise WorkbookInvalidationConflictError(
                "报销导入行在应用期间消失，整批未写入，请重试"
            )
        candidates = (
            find_ownership_candidates(
                session,
                linked_sales_order_no=raw.linked_sales_order_no,
                expense_date=raw.expense_date,
            )
            if raw.expense_date is not None else ()
        )
        candidate_projects = {candidate.project_id for candidate in candidates}
        current_attr = session.get(
            MaintenanceProjectExpenseAttribution, expense_id_for(raw_id)
        )
        target_project_id: str | None = None
        if len(candidate_projects) == 1:
            target_project_id = next(iter(candidate_projects))
        elif current_attr is not None:
            target_project_id = current_attr.project_id
        else:
            fallback = fallback_projects.get(
                normalize_contract_no(raw.linked_sales_order_no), set()
            )
            if len(fallback) == 1:
                target_project_id = next(iter(fallback))
        if target_project_id is None:
            attribution_unowned_skipped += 1
            continue
        if target_project_id not in states:
            raise WorkbookInvalidationConflictError(
                "报销导入期间出现预锁集合外的项目归属，整批未写入，请重试"
            )
        # 锁序协议：先归因行，再事实行（与费用归集工作簿 apply 同序；autoflush=False
        # 下 delete 只是 pending，必须显式 flush 后才去锁事实行，否则实际落库顺序反过来
        # 与并发写者成环——对抗核验实跑出 DeadlockDetected）。
        duplicate_attr = session.scalar(
            select(MaintenanceProjectExpenseAttribution).where(
                MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                MaintenanceProjectExpenseAttribution.expense_ref == expense_ref_for(raw),
                MaintenanceProjectExpenseAttribution.expense_id
                != expense_id_for(raw_id),
            ).with_for_update()
        )
        if duplicate_attr is None and raw_key_family(raw_id) == KEY_FAMILY_NATIVE \
                and raw.expense_date is not None:
            # 旧视图既无数据ID也无序号时落成 EXP: 内容键：有单号则 expense_ref 只有单号，
            # 连单号都没有则 expense_ref 就是 EXP 键本身——两种都与带序号原生行的 ref 永不
            # 相等，不处理就是静默双计。按**内容摘要**直接找旧归因（不依赖任一侧有无单号，
            # Codex P1）：找到即逐字节同内容，接管；同单号却对不上摘要的，上报 unresolved，
            # 绝不猜。
            digest = content_key_digest(
                xsdd=raw.linked_sales_order_no, expense_date=raw.expense_date,
                amount=raw.amount, reason=raw.reason, person=raw.person)
            by_content = session.scalar(
                select(MaintenanceProjectExpenseAttribution).where(
                    MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                    MaintenanceProjectExpenseAttribution.expense_id != expense_id_for(raw_id),
                    or_(
                        MaintenanceProjectExpenseAttribution.raw_expense_line_id.like(f"EXP:{digest}#%"),
                        MaintenanceProjectExpenseAttribution.expense_id.like(f"bxd:EXP:{digest}#%"),
                    ),
                ).with_for_update()
            )
            if by_content is not None:
                duplicate_attr = by_content
            elif raw.bxd_no and raw.line_no is not None:
                seqless = session.scalar(
                    select(MaintenanceProjectExpenseAttribution).where(
                        MaintenanceProjectExpenseAttribution.project_id == target_project_id,
                        MaintenanceProjectExpenseAttribution.expense_ref == raw.bxd_no,
                        MaintenanceProjectExpenseAttribution.expense_id != expense_id_for(raw_id),
                    )
                )
                key = raw_backed_key(seqless) if seqless is not None else None
                if key and raw_key_family(key) == KEY_FAMILY_CONTENT:
                    attribution_legacy_unresolved += 1
                    _log.warning(
                        "expense identity unresolved: batch=%s project=%s bxd=%s "
                        "seqless_legacy=%s native=%s (content digest mismatch)",
                        batch_id, target_project_id, raw.bxd_no, key, raw_id,
                    )
        if duplicate_attr is None and raw_key_family(raw_id) == KEY_FAMILY_NATIVE \
                and raw.data_status not in expense_void.VOID_STATUSES:
            # 孤儿旧键行：与本原生行同一业务身份（同合同域 + 同 单号#序号，或同内容摘要），
            # 但从未建成归因——接管碰不到它（没有旧归因可让位），它却仍生效：预算看板按事
            # 实行汇总会双计，合同重算守卫会把它当真重复（2026-09-05 验收③）。一并带审计作废。
            orphan_filters = [
                FProjectExpense.raw_line_id != raw_id,
                or_(FProjectExpense.data_status.is_(None),
                    FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
            ]
            identity_filter = None
            if raw.bxd_no and raw.line_no is not None:
                identity_filter = and_(FProjectExpense.bxd_no == raw.bxd_no,
                                       FProjectExpense.line_no == raw.line_no)
            if raw.expense_date is not None:
                digest_like = FProjectExpense.raw_line_id.like(
                    f"EXP:{content_key_digest(xsdd=raw.linked_sales_order_no, expense_date=raw.expense_date, amount=raw.amount, reason=raw.reason, person=raw.person)}#%")
                identity_filter = digest_like if identity_filter is None else or_(identity_filter, digest_like)
            if identity_filter is not None:
                for orphan in session.scalars(
                    select(FProjectExpense).where(*orphan_filters, identity_filter).with_for_update()
                ).all():
                    if raw_key_family(orphan.raw_line_id) == KEY_FAMILY_NATIVE:
                        continue                                   # 同形态不同键＝真重复，留给归因守卫
                    if normalize_contract_no(orphan.linked_sales_order_no) != normalize_contract_no(
                            raw.linked_sales_order_no):
                        continue                                   # 跨合同域不是同一笔账
                    if session.get(MaintenanceProjectExpenseAttribution,
                                   expense_id_for(orphan.raw_line_id)) is not None:
                        continue                                   # 有归因的走下面的接管路径
                    if _void_raw_expense_row(
                        session, orphan, batch_id=batch_id, operated_by=operated_by,
                        table="f_project_expense(键形态孤儿作废·原生键为准)",
                        changed_raw_ids=changed_raw_ids,
                        extra_after={"superseded_by": expense_id_for(raw_id)},
                    ):
                        attribution_legacy_orphans_voided += 1
                        identity_voided_raw_ids.add(orphan.raw_line_id)
                        retired_raw_ids.add(orphan.raw_line_id)
                        if orphan.linked_sales_order_no:
                            identity_contracts.add(orphan.linked_sales_order_no)
                        _log.info(
                            "expense identity orphan voided: batch=%s project=%s ref=%s orphan=%s native=%s",
                            batch_id, target_project_id, expense_ref_for(raw), orphan.raw_line_id, raw_id,
                        )
        if duplicate_attr is not None:
            existing_key = raw_backed_key(duplicate_attr)
            counterpart = session.scalar(
                select(FProjectExpense)
                .where(FProjectExpense.raw_line_id == existing_key)
                .with_for_update()
            ) if existing_key else None
            verdict = duplicate_identity_verdict(existing_key, raw_id) if existing_key else "conflict"
            same_contract = (
                counterpart is not None
                and normalize_contract_no(counterpart.linked_sales_order_no)
                == normalize_contract_no(raw.linked_sales_order_no)
            )
            reject_reason = None
            if existing_key is None:
                reject_reason = "既有归因是手工独立归因，不参与键形态判定"
            elif not same_contract:
                # 复合键的 @合同域hash 正是为了让跨合同同名单号不互撞；接管只在同合同域内
                reject_reason = "两把键分属不同合同域"
            elif verdict == "keep_native" and not (
                duplicate_attr.normalized_status == "approved"
                and counterpart.data_status not in expense_void.VOID_STATUSES
                and existing_key not in decision.void_ids
            ):
                # 原生侧已作废/正被本批缺行作废：再把来行作废就是两把键都没了、整条
                # 业务行从所有读模型消失且回执不报错。退回整批拒绝（与改动前一致）。
                reject_reason = "原生键行已作废或正被本批作废，来行为遗留形态"
            if reject_reason is None and verdict == "takeover":
                legacy_contract, amount_changed, voided_here = _retire_legacy_expense_identity(
                    session, duplicate_attr=duplicate_attr, legacy_raw=counterpart,
                    successor=raw, batch_id=batch_id, operated_by=operated_by,
                    changed_raw_ids=changed_raw_ids,
                )
                attribution_legacy_takeovers += 1
                takeovers_amount_changed += int(amount_changed)
                retired_raw_ids.add(existing_key)
                if voided_here:
                    # 锚定修复模式下旧键行不在 incoming，缺行作废循环已先把它作废并计入
                    # expense_rows_voided——同一物理行不能再进 voided_by_identity（Codex P2）
                    identity_voided_raw_ids.add(existing_key)
                if legacy_contract:
                    identity_contracts.add(legacy_contract)
                if raw_key_family(existing_key) == KEY_FAMILY_COMPOSITE:
                    # 同一报销单在旧键域下仍生效、且不在本表的其它明细行：本表可能只覆盖了
                    # 该单的一部分（序号重排 + 部分导出），接管后会多计——回执提示核对
                    scope = existing_key.rsplit("@", 1)[-1]
                    legacy_siblings_active += session.scalar(
                        select(func.count()).select_from(FProjectExpense).where(
                            FProjectExpense.bxd_no == counterpart.bxd_no,
                            FProjectExpense.raw_line_id.like(f"%@{scope}"),
                            FProjectExpense.raw_line_id != existing_key,
                            or_(FProjectExpense.data_status.is_(None),
                                FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
                            FProjectExpense.raw_line_id.not_in(incoming_ids) if incoming_ids else true(),
                        )
                    ) or 0
                _log.info(
                    "expense identity takeover: batch=%s project=%s ref=%s legacy=%s native=%s",
                    batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id,
                )
            elif reject_reason is None and verdict == "keep_native":
                if _void_raw_expense_row(
                    session, raw, batch_id=batch_id, operated_by=operated_by,
                    table="f_project_expense(键形态降级跳过·遗留键行作废)",
                    changed_raw_ids=changed_raw_ids,
                    extra_after={"superseded_by": expense_id_for(existing_key)},
                ):
                    attribution_legacy_skipped += 1
                    identity_voided_raw_ids.add(raw_id)
                    if raw.linked_sales_order_no:
                        identity_contracts.add(raw.linked_sales_order_no)
                    _log.info(
                        "expense identity legacy skipped: batch=%s project=%s ref=%s native=%s legacy=%s",
                        batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id,
                    )
                continue
            else:
                # 同形态不同键＝真重复（如报销单退回重提换了数据ID），或上面判定不满足
                # 接管前提。绝不让旧归因在业务身份撞车后继续计数：整批受控拒绝。
                attribution_duplicates_skipped += 1
                why = reject_reason or "同形态不同键，属真重复"
                _log.warning(
                    "expense import duplicate identity: batch=%s project=%s ref=%s "
                    "existing=%s incoming=%s reason=%s",
                    batch_id, target_project_id, expense_ref_for(raw), existing_key, raw_id, why,
                )
                raise ImportIntegrityError(
                    "报销导入出现同项目重复费用单号与序号，整批未写入，请先治理重复行"
                    f"（{expense_ref_for(raw)}，项目 {target_project_id}：{why}；"
                    f"既有键 {existing_key or duplicate_attr.expense_id} / 本次键 {raw_id}）"
                )
        try:
            sync_result = sync_attribution_from_raw(
                session,
                raw=raw,
                project_id=target_project_id,
                status_mapping_version="expense-import-v2",
            )
        except OwnershipConflictError as exc:
            _log.warning(
                "expense import ownership conflict: batch=%s project=%s raw=%s: %s",
                batch_id, target_project_id, raw_id, exc,
            )
            raise ImportIntegrityError(
                "报销历史合同与项目归属冲突，整批未写入，请先治理合同归属"
            ) from exc
        except ExpenseIntegrityError as exc:
            # Once a project owner is known, omitting its canonical row would hide
            # a real completeness gap; for existing rows it would additionally
            # preserve a stale mapped+approved amount.  Keep raw, attribution and
            # workbook revision atomic by rejecting the whole batch.
            _log.warning(
                "expense import row not projectable: batch=%s project=%s raw=%s: %s",
                batch_id, target_project_id, raw_id, exc,
            )
            raise ImportIntegrityError(
                "报销导入行缺少日期或完整税额，无法安全刷新项目归因，整批未写入"
            ) from exc
        if not sync_result.changed:
            continue
        attributions_synced += 1
        changed_project_ids.update(sync_result.affected_project_ids)
        for project_id in sync_result.affected_project_ids:
            bucket = attribution_counts.setdefault(
                project_id, {"created": 0, "updated": 0}
            )
            bucket["created" if sync_result.created else "updated"] += 1
    for project_id in sorted(changed_project_ids):
        _project_ops._fact_audit(
            session,
            project_id=project_id,
            entity_type="expense",
            entity_id=f"import:{batch_id}",
            action="bulk_sync",
            before=None,
            after=attribution_counts.get(project_id, {}),
            reason=f"报销导入同步项目归因（batch {batch_id}）",
            operated_by=operated_by or "system",
        )
        _project_ops.bump_locked_workbook_revision(
            session, state=states[project_id]
        )

    if decision.suppressed_reason and contracts:
        # 抑制时不按合同扩宽 scope（不锁、不同步那些旧行），被保留的行数单独 COUNT：
        # 回执必须说清「本该作废多少行没作废」。与 expense_void.classify 同口径：NULL
        # 状态也是作废候选（三值逻辑下裸 NOT IN 会把 NULL 排除，Codex P2）。本批因键形态
        # 接管而作废的行不算「被保留」——它们单列在 expense_rows_voided_by_identity。
        excluded = sorted(set(incoming_ids) | identity_voided_raw_ids)
        void_protected = session.scalar(
            select(func.count()).select_from(FProjectExpense).where(
                FProjectExpense.linked_sales_order_no.in_(sorted(contracts)),
                or_(FProjectExpense.data_status.is_(None),
                    FProjectExpense.data_status.not_in(sorted(expense_void.VOID_STATUSES))),
                FProjectExpense.raw_line_id.not_in(excluded) if excluded else true(),
            )
        ) or 0

    previous_contracts = {
        row.linked_sales_order_no
        for row in existing_scope.values()
        if row.linked_sales_order_no
    }
    changed_contracts = set(contracts) | previous_contracts | identity_contracts
    if changed_contracts and (
        changed_raw_ids or voided or identity_voided_raw_ids
    ):
        _invalidate_expense_snapshot_state(
            session,
            contracts=changed_contracts,
            batch_id=batch_id,
            operated_by=operated_by,
        )
    return {
        "source_rows_total": result.rows_total,
        "fact_rows_inserted": stats["inserted"],
        "fact_rows_updated": stats["updated"],
        "fact_rows_skipped": stats["skipped"],
        "fact_rows_error": sum(1 for e in result.errors if e.error_type not in SOFT_ERROR_TYPES),
        "rows_inactive": result.rows_inactive,
        "expense_rows_replaced": replaced,
        "expense_rows_voided": voided,
        # 「本该作废、但因抑制而保留」的旧行数。>0 ⇒ 删除侧未生效——回执必须显示，
        # 否则用户会以为「以本表为准」已完全生效（作废是减钱动作，留旧账比丢账安全，
        # 但不能不说）。原因见 expense_void_suppressed_reason。
        "expense_rows_void_protected": void_protected,
        "expense_void_suppressed_reason": decision.suppressed_reason,
        # 本批实际执行的作废集合摘要（与预演令牌里的指纹同一算法），回执可对账。
        "expense_void_fingerprint": void_fingerprint,
        # 被排除的无合同行（客户的公司日常开销即此类）：本次未入库，也未牵连旧行。
        "expense_rows_dropped_no_contract": void_inputs.dropped_no_contract,
        # Count canonical rows, not project-side invalidations.  One attribution
        # moved P→Q touches two revisions/audits but is still one synced row.
        "expense_attributions_synced": attributions_synced,
        "expense_attribution_duplicates_skipped": attribution_duplicates_skipped,
        # 同一业务行换了导出视图：原生数据ID键接管旧复合/内容键（旧归因让位、旧事实行作废）
        "expense_attribution_legacy_takeovers": attribution_legacy_takeovers,
        # 原生键已是权威、来行是旧视图的重复导出：跳过并作废来行，不降级
        "expense_attribution_legacy_skipped": attribution_legacy_skipped,
        # 本批因键形态接管/跳过而作废的事实行（不在 expense_rows_voided 里；减钱动作，回执单列）
        "expense_rows_voided_by_identity": len(identity_voided_raw_ids),
        # 无序号的 EXP 内容键归因与带序号原生行同单号但内容摘要对不上：未接管，需人工治理
        "expense_attribution_legacy_unresolved": attribution_legacy_unresolved,
        # 从未建成归因、却与本批原生行同一业务身份的旧键事实行：一并作废（看板不双计）
        "expense_attribution_legacy_orphans_voided": attribution_legacy_orphans_voided,
        # 接管时金额与旧行不同的次数（源端更正金额属合法，但必须可复核）
        "expense_attribution_legacy_takeovers_amount_changed": takeovers_amount_changed,
        # 接管所在报销单在旧键域下仍生效且不在本表的其它明细行数：>0 提示本表未完整覆盖该单
        "expense_attribution_legacy_siblings_active": legacy_siblings_active,
        "expense_attribution_unowned_skipped": attribution_unowned_skipped,
        "workbook_projects_bumped": len(changed_project_ids),
        "import_mode": mode,
    }
