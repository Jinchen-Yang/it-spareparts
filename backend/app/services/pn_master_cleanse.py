"""PN 主数据清洗（T5）：S0–S7 可重跑，itsp 写操作只经 pn-master 集成接口。

业务依据是 ``.task/方案.md`` 第 9 节 D1–D7 与 ``.task/TASK.md``：
- S1 跟随 shop 已有合并（D3）；
- S2 处理唯一重复组（D1）；
- S3 把六个只差标点/空格的商品对接已有 part（D2 前六个）；
- S4 为其余无 active link 的有效商品建档（D5），近似重复/墓碑转人工清单；
- S5 把 shop 人工资料并入 itsp（D4），锁定冲突转人工清单；
- S6 复用 T4 的增量同步刷新快照；S7 做前后守恒核对。

可重跑：每个 itsp 写请求的 ``X-Request-Id`` 由 ``uuid5(固定命名空间, "<步骤>:<对象>")``
生成，中断后重跑会命中 itsp 幂等回放；每一步先读当前状态，已完成即跳过。
每个商品的 shop 侧改动都在 itsp 成功之后单独小事务提交。
"""

import argparse
import csv
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import func, select

from app.catalog_import_models import CatalogPartLink
from app.config import Settings, get_settings
from app.db import Database
from app.models import PN, SKU, AuditLog, Image, ImportRow, StockTxn, now_utc
from app.services.catalog import forget_manual_catalog_fields, refresh_catalog
from app.services.itsp_catalog import ITSP_SPEC_UNITS, SHOP_FIELD_TO_ITSP, itsp_spec_key
from app.services.itsp_pn_master import (
    PnMasterConflict,
    PnMasterRejected,
    PnMasterUnavailable,
    build_pn_master_client,
    normalize_spec_units,
)
from app.services.pn import normalize_pn
from app.services.pn_master_sync import run_sync

ACTOR_USER = "pn-cleanse"
SOURCE_NAMESPACE = "itsp"
# 固定命名空间：同一 (步骤, 对象) 永远得到同一个幂等键。
NAMESPACE = UUID("b6f3f0e2-5c1a-5a0e-9d0a-6f5f4c3b2a10")

D3_SOURCE_PART_ID = 255294
D3_TARGET_PART_ID = 7407
D3_REASON = "D3 跟随 shop 已有合并"

D1_REAL_PN = "789897-001"
D1_SHELL_PN = "HP惠普 331FLR 789897-001 629135-B21 629133-002"
D1_MERGED_LINK_PART_ID = 3816
D1_TARGET_PART_ID = 8446

# D2 前六个：shop 写法 → 已有 itsp part。第七个（中兴R5300G4服务器整机）按 D10
# 强制新建；itsp 会把它判为与 part 78134（R5300 G4 硬盘盘架）近似。
D2_PAIRS: tuple[tuple[str, int], ...] = (
    ("G0508SDPSA_170200", 9229),
    ("YZMB-00882-104", 1054),
    ("HYGON.7265", 252335),
    ("V100-PCIE-16G", 8485),
    ("BROCADE X6-4整机", 314656),
    ("SUN T5-2整机", 5796),
)

# D10：默认强制新建清单。itsp 的 near_duplicate 只是提示，业务已确认此 PN 是整机，
# 与 part 78134 的硬盘盘架不是同一商品；仅此一个默认 force。
FORCE_CREATE_PNS: tuple[str, ...] = ("中兴R5300G4服务器整机",)

# D9：这两个 shop 商品各自与已 link 的商品共用同一 itsp 型号，保持两个商品不合并；
# S3 的「非空壳不动 + conflicts.csv」就是该决定的实现。
D9_CONFLICT_PNS: tuple[str, ...] = ("V100-PCIE-16G", "BROCADE X6-4整机")

# 人工清单字段名沿用 docs/pn-shared/待人工裁决_字段冲突18处.csv 的写法。
FIELD_LABELS = {
    "brand": "品牌",
    "manufacturer": "制造商",
    "category_major": "一级品类",
    "category_minor": "二级品类",
    "summary": "描述",
}
# itsp 字段长度上限与 master_edit._clean_fields 一致；超限值留在本地，不截断。
FIELD_LIMITS = {
    "brand": 128,
    "manufacturer": 128,
    "category_major": 64,
    "category_minor": 128,
}
# 这些来源的资料才允许送出 itsp；AI 结果只留在 shop。
EXPORTABLE_SOURCES = {"manual", "excel", "legacy"}

NEAR_DUPLICATE_COLUMNS = ["PN", "商品ID", "候选PN", "候选说明", "原因"]
CONFLICT_COLUMNS = ["PN", "商品ID", "part_id", "原因", "当前绑定商品"]
MANUAL_CONFLICT_COLUMNS = [
    "序号",
    "PN",
    "字段",
    "itsp 的值",
    "shop 的值",
    "裁决（填 itsp / shop / 自定义新值）",
    "备注",
]


class CleanseError(Exception):
    """清洗无法继续的状态错误（数据前提不成立、上游不可用等）。"""


class CleanseAssertionError(CleanseError):
    """S7 强制断言失败；apply 必须非零退出。"""

    def __init__(self, failures: list[str]):
        super().__init__("；".join(failures))
        self.failures = failures


def request_id(step: str, key) -> UUID:
    """确定性幂等键：<步骤>:<shop pn_id 或 part_id>。"""
    return uuid5(NAMESPACE, f"{step}:{key}")


def _parse_version(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def _text(value) -> str:
    return str(value).strip() if value is not None else ""


def _present(value) -> bool:
    return value is not None and str(value).strip() != ""


def _normalize_decision_label(value: str) -> str:
    """裁决标签容忍空格（「候选 1」等价「候选1」）；自定义 PN 保留原样。"""
    text = (value or "").strip()
    compact = re.sub(r"\s+", "", text)
    if compact in {"新建", "候选1", "候选2", "候选3"}:
        return compact
    return text


def _valid_product_conditions():
    return (PN.catalog_active.is_(True), PN.merged_into_id.is_(None))


def is_pure_shell(session, pn: PN) -> bool:
    """纯空壳：好坏库存 0、无 stock_txn、无未删除图片、无入库明细、无人工资料。"""
    if pn.manual_catalog:
        return False
    stock = session.scalar(
        select(func.coalesce(func.sum(SKU.qty_on_hand), 0)).where(SKU.pn_id == pn.id)
    )
    if stock:
        return False
    if session.scalar(
        select(StockTxn.id)
        .join(SKU, SKU.id == StockTxn.sku_id)
        .where(SKU.pn_id == pn.id)
        .limit(1)
    ):
        return False
    if session.scalar(
        select(Image.id)
        .where(Image.pn_id == pn.id, Image.status != "deleted")
        .limit(1)
    ):
        return False
    if session.scalar(
        select(ImportRow.id)
        .join(SKU, SKU.id == ImportRow.sku_id)
        .where(SKU.pn_id == pn.id)
        .limit(1)
    ):
        return False
    return True


def _audit(session, pn_id: UUID, action: str, detail: dict) -> None:
    session.add(
        AuditLog(
            actor_id=None,
            action=action,
            entity="pn",
            entity_id=pn_id,
            detail={"actor": ACTOR_USER, **detail},
        )
    )


def _shop_snapshot(session) -> dict:
    valid = _valid_product_conditions()
    stock = {
        grade: int(total or 0)
        for grade, total in session.execute(
            select(SKU.grade, func.sum(SKU.qty_on_hand))
            .join(PN, PN.id == SKU.pn_id)
            .where(*valid)
            .group_by(SKU.grade)
        ).all()
    }
    images = {
        status: count
        for status, count in session.execute(
            select(Image.status, func.count(Image.id))
            .join(PN, PN.id == Image.pn_id)
            .where(*valid)
            .group_by(Image.status)
        ).all()
    }
    links = dict(
        session.execute(
            select(CatalogPartLink.status, func.count(CatalogPartLink.part_id)).group_by(
                CatalogPartLink.status
            )
        ).all()
    )
    bad_links = [
        part_id
        for part_id in session.scalars(
            select(CatalogPartLink.part_id)
            .join(PN, PN.id == CatalogPartLink.pn_id)
            .where(
                CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                CatalogPartLink.pn_id.is_not(None),
                (PN.catalog_active.is_(False)) | (PN.merged_into_id.is_not(None)),
            )
        )
    ]
    return {
        "valid_products": session.scalar(
            select(func.count(PN.id)).where(*valid)
        ),
        "stock": stock,
        "images": images,
        "links": links,
        "links_to_inactive_parts": sorted(bad_links),
    }


def _itsp_snapshot(provider) -> dict:
    """经集成接口枚举 part 与别名：changes 分页 + batch-get 取 aliases。

    PartDetail 契约没有总数接口；changes 的 after 是不透明游标，只原样续页。
    """
    statuses: dict[int, str] = {}
    cursor = None
    while True:
        envelope = provider.changes(after=cursor, limit=500, actor_user=ACTOR_USER)
        for item in envelope["items"]:
            statuses[item["part_id"]] = item["status"]
        if not envelope["has_more"]:
            break
        cursor = envelope["next_cursor"]
        if not cursor:
            raise CleanseError("itsp changes 非空页缺少 next_cursor")
    aliases = 0
    aliases_active = 0
    ids = sorted(statuses)
    for start in range(0, len(ids), 200):
        batch = provider.batch_get(ids[start : start + 200], actor_user=ACTOR_USER)
        for detail in batch["items"]:
            for alias in detail.get("aliases") or []:
                aliases += 1
                if alias.get("status") == "active":
                    aliases_active += 1
    return {
        "active": sum(1 for status in statuses.values() if status == "active"),
        "merged": sum(1 for status in statuses.values() if status == "merged"),
        "aliases": aliases,
        "aliases_active": aliases_active,
        "part_ids": set(statuses),
    }


def _write_json(path: Path, payload) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def _write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


@dataclass
class _Journal:
    path: Path
    handle: object | None = None

    def open(self) -> None:
        self.handle = self.path.open("w", encoding="utf-8")

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None

    def write(
        self, step: str, obj, action: str, result, request_id_value=None, *, write=False
    ) -> None:
        record = {
            "time": now_utc().isoformat(),
            "step": step,
            "object": str(obj),
            "action": action,
            "result": result,
            "request_id": str(request_id_value) if request_id_value else None,
            "write": bool(write),
        }
        if self.handle is not None:
            self.handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.handle.flush()


@dataclass
class _PlanItem:
    step: str
    action: str
    detail: dict = field(default_factory=dict)


class PnCleanse:
    def __init__(
        self,
        sessions,
        settings: Settings,
        provider,
        out: Path,
        *,
        d2_pairs: tuple[tuple[str, int], ...] | None = None,
        force_create=None,
        near_dup_decisions=None,
    ):
        self.sessions = sessions
        self.settings = settings
        self.provider = provider
        self.out = Path(out)
        self.d2_pairs = D2_PAIRS if d2_pairs is None else tuple(d2_pairs)
        self.force_create = {
            normalize_pn(value)
            for value in (*FORCE_CREATE_PNS, *(force_create or ()))
        }
        self.near_dup_decisions: list[dict] = []
        self._near_decision_index: dict[str, dict] = {}
        self._decision_processed: set[str] = set()
        self.known_near_duplicates: dict[str, list[dict]] = {}
        if near_dup_decisions:
            self._register_near_decisions(near_dup_decisions)
        self.journal = _Journal(self.out / "journal.jsonl")
        self.counts: Counter = Counter()
        self.write_count = 0
        self.near_duplicates: list[list] = []
        self.conflicts: list[list] = []
        self.manual_conflicts: list[list] = []
        self.near_duplicate_pn_ids: set = set()
        self.conflict_pn_ids: set = set()
        self.planned_s3_bound_ids: set = set()
        self.deactivated_pn_ids: set = set()
        self.s4_created = 0
        self.s1_merged = False
        self.before_part_ids: set = set()
        self.before_payload: dict = {}
        self.assertions: list[tuple[str, bool, str]] = []

    # ---------------------------------------------------------------- 公共入口
    def plan(self) -> dict:
        self.out.mkdir(parents=True, exist_ok=True)
        with self.sessions() as session:
            shop = _shop_snapshot(session)
        itsp = _itsp_snapshot(self.provider)
        before = {
            "generated_at": now_utc().isoformat(),
            "shop": shop,
            "itsp": {key: value for key, value in itsp.items() if key != "part_ids"},
        }
        _write_json(self.out / "before.json", before)

        items = self._plan_items(shop, itsp)
        plan_payload = {
            "generated_at": before["generated_at"],
            "before": before,
            "steps": [
                {"step": item.step, "action": item.action, **item.detail} for item in items
            ],
        }
        _write_json(self.out / "plan.json", plan_payload)
        (self.out / "REPORT.md").write_text(
            self._render_plan_report(before, items), encoding="utf-8"
        )
        return plan_payload

    def apply(
        self,
        *,
        decisions: Path | None = None,
        near_dup_decisions: Path | None = None,
        force_create: Path | None = None,
    ) -> dict:
        self.out.mkdir(parents=True, exist_ok=True)
        if force_create:
            self.force_create.update(self._read_force_create(force_create))
        if near_dup_decisions:
            self.near_dup_decisions = []
            self._near_decision_index = {}
            self._decision_processed = set()
            self._register_near_decisions(
                self._read_near_dup_decisions(near_dup_decisions)
            )
        # 必须在 journal 以 "w" 打开前读取上一轮清单/日志，否则会被本次截断。
        self.known_near_duplicates = self._load_known_near_duplicates()
        self.journal.open()
        with self.sessions() as session:
            shop_before = _shop_snapshot(session)
        itsp_before = _itsp_snapshot(self.provider)
        self.before_part_ids = set(itsp_before["part_ids"])
        before = {
            "generated_at": now_utc().isoformat(),
            "shop": shop_before,
            "itsp": {key: value for key, value in itsp_before.items() if key != "part_ids"},
        }
        self.before_payload = before
        _write_json(self.out / "before.json", before)
        try:
            self._run_s1()
            self._run_s2()
            self._run_s3()
            self._run_s4()
            self._run_alias_ensure()
            self._run_s5(self._read_decisions(decisions) if decisions else {})
            self._run_s6()
            with self.sessions() as session:
                shop_after = _shop_snapshot(session)
            itsp_after = _itsp_snapshot(self.provider)
            after = {
                "generated_at": now_utc().isoformat(),
                "shop": shop_after,
                "itsp": {key: value for key, value in itsp_after.items() if key != "part_ids"},
            }
            _write_json(self.out / "after.json", after)
            self._assert(after, itsp_after)
            self.counts["s7_assertions"] = len(self.assertions)
        except Exception as failure:
            self._write_manifests()
            (self.out / "REPORT.md").write_text(
                self._render_failure_report(failure), encoding="utf-8"
            )
            raise
        finally:
            self.journal.close()
        self._write_manifests()
        (self.out / "REPORT.md").write_text(
            self._render_apply_report(before, after), encoding="utf-8"
        )
        return {
            "status": "ok",
            "counts": dict(self.counts),
            "write_count": self.write_count,
            "assertions": len(self.assertions),
        }

    def _write_manifests(self) -> None:
        _write_csv(self.out / "near_duplicates.csv", NEAR_DUPLICATE_COLUMNS, self.near_duplicates)
        _write_csv(self.out / "conflicts.csv", CONFLICT_COLUMNS, self.conflicts)
        _write_csv(
            self.out / "manual_conflicts.csv", MANUAL_CONFLICT_COLUMNS, self.manual_conflicts
        )

    # ---------------------------------------------------------------- itsp 读
    def _part(self, part_id: int) -> dict:
        try:
            return self.provider.get_part(part_id, actor_user=ACTOR_USER)
        except PnMasterRejected as failure:
            if failure.status == 404:
                raise CleanseError(f"itsp part {part_id} 不存在") from None
            raise
        except PnMasterUnavailable as failure:
            raise CleanseError(f"itsp part {part_id} 读取失败: {failure}") from None

    def _lookup(self, pn_raw: str) -> dict:
        return self.provider.lookup(pn_raw, actor_user=ACTOR_USER)

    # ---------------------------------------------------------------- 店铺写入
    def _product_by_norm(self, session, display: str, *, required=True) -> PN | None:
        pn = session.scalar(
            select(PN).where(
                PN.pn_norm == normalize_pn(display),
                PN.catalog_active.is_(True),
                PN.merged_into_id.is_(None),
            )
        )
        if pn is None and required:
            raise CleanseError(f"找不到有效 shop 商品: {display}")
        return pn

    def _clear_other_links(self, session, pn_id: UUID, keep_part_id: int, *, step: str):
        others = list(
            session.scalars(
                select(CatalogPartLink).where(
                    CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                    CatalogPartLink.pn_id == pn_id,
                    CatalogPartLink.part_id != keep_part_id,
                )
            )
        )
        for link in others:
            link.pn_id = None
            _audit(
                session,
                pn_id,
                "pn.cleanse_link_unbind",
                {"step": step, "part_id": link.part_id, "reason": "pn_id 唯一，先解绑旧 link"},
            )
            self.counts[f"{step}_unbind"] += 1
            self.write_count += 1
        # 部分唯一索引是立即约束：必须先把旧 pn_id 落成 NULL，再绑定新 link。
        if others:
            session.flush()
        return others

    def _bind_link(
        self,
        session,
        *,
        part_id: int,
        pn: PN,
        pn_std: str,
        version: str | None,
        step: str,
        request_id_value=None,
    ) -> CatalogPartLink:
        self._clear_other_links(session, pn.id, part_id, step=step)
        link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, part_id))
        now = now_utc()
        upstream_at = _parse_version(version) or now
        if link is None:
            link = CatalogPartLink(
                source_namespace=SOURCE_NAMESPACE,
                part_id=part_id,
                pn_id=pn.id,
                pn_std=pn_std[:256],
                status="active",
                merged_into_part_id=None,
                upstream_updated_at=upstream_at,
                last_seen_at=now,
            )
            session.add(link)
        else:
            link.pn_id = pn.id
            link.pn_std = pn_std[:256]
            link.status = "active"
            link.merged_into_part_id = None
            link.upstream_updated_at = upstream_at
            link.last_seen_at = now
        _audit(
            session,
            pn.id,
            "pn.cleanse_link_bind",
            {
                "step": step,
                "part_id": part_id,
                "pn_std": pn_std,
                "request_id": str(request_id_value) if request_id_value else None,
            },
        )
        self.counts[f"{step}_bind"] += 1
        self.write_count += 1
        return link

    def _ensure_alias(self, part_id: int, pn_raw: str, *, step: str, detail=None) -> str:
        """登记 shop 写法别名；409 alias_exists 且同 part 视为已完成。"""
        detail = detail or self._part(part_id)
        for alias in detail.get("aliases") or []:
            if alias.get("pn_raw") == pn_raw:
                if alias.get("part_id") == part_id:
                    self.counts[f"{step}_alias_exists"] += 1
                    return "exists"
                self.counts[f"{step}_alias_conflict"] += 1
                return "conflict"
        rid = request_id(f"{step}-alias", part_id)
        try:
            self.provider.create_alias(
                pn_raw=pn_raw,
                part_id=part_id,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
        except PnMasterRejected as failure:
            if failure.code == "alias_exists":
                if failure.detail.get("part_id") == part_id:
                    self.counts[f"{step}_alias_exists"] += 1
                    return "exists"
                self.counts[f"{step}_alias_conflict"] += 1
                return "conflict"
            raise
        self.counts[f"{step}_alias_create"] += 1
        self.write_count += 1
        return "created"

    # ---------------------------------------------------------------- S4.5 别名补登记
    def _alias_candidates(self):
        """shop 写法与 itsp pn_std 不同、且已绑定有效商品的 link。

        D1/D2/M4 裁决/带别名的 lookup 绑定都可能在上次运行的中断点漏登记别名；
        单独扫一遍，保证补登记可重跑。
        """
        with self.sessions() as session:
            rows = session.execute(
                select(
                    PN.id,
                    PN.pn_display,
                    CatalogPartLink.part_id,
                    CatalogPartLink.pn_std,
                )
                .join(
                    CatalogPartLink,
                    (CatalogPartLink.pn_id == PN.id)
                    & (CatalogPartLink.source_namespace == SOURCE_NAMESPACE)
                    & (CatalogPartLink.status == "active"),
                )
                .where(*_valid_product_conditions())
                .order_by(PN.created_at, PN.id)
            ).all()
        return [
            (pn_id, display, part_id, pn_std)
            for pn_id, display, part_id, pn_std in rows
            if normalize_pn(display) != normalize_pn(pn_std)
        ]

    def _run_alias_ensure(self) -> None:
        candidates = self._alias_candidates()
        if not candidates:
            self.counts["S4.5_alias_none"] += 1
            self.journal.write("S4.5", "aliases", "ensure_alias", "none", write=False)
            return
        for pn_id, display, part_id, pn_std in candidates:
            try:
                detail = self._part(part_id)
            except CleanseError as failure:
                self.counts["S4.5_alias_unavailable"] += 1
                self._add_conflict(
                    None,
                    part_id,
                    f"别名核对读取 part 失败: {failure}",
                    pn_std,
                    pn_id=pn_id,
                    display=display,
                )
                continue
            if detail.get("status") != "active":
                self.counts["S4.5_alias_unavailable"] += 1
                self._add_conflict(
                    None,
                    part_id,
                    "link 指向已合并 part，无法登记别名",
                    pn_std,
                    pn_id=pn_id,
                    display=display,
                )
                continue
            status = self._ensure_alias(part_id, display, step="S4.5", detail=detail)
            if status == "conflict":
                self._add_conflict(
                    None,
                    part_id,
                    "shop 写法别名已属于其他 part",
                    pn_std,
                    pn_id=pn_id,
                    display=display,
                )
            self.journal.write(
                "S4.5",
                part_id,
                "ensure_alias",
                status,
                request_id("S4.5-alias", part_id),
                write=status == "created",
            )

    def _plan_alias_ensure(self) -> list[_PlanItem]:
        candidates = self._alias_candidates()
        if not candidates:
            return [_PlanItem("S4.5", "ensure_alias", {"count": 0})]
        part_ids = sorted({candidate[2] for candidate in candidates})
        details = {}
        for start in range(0, len(part_ids), 200):
            batch = self.provider.batch_get(
                part_ids[start : start + 200], actor_user=ACTOR_USER
            )
            details.update({item["part_id"]: item for item in batch["items"]})
        items = []
        for pn_id, display, part_id, pn_std in candidates:
            detail = details.get(part_id)
            if detail is None or detail.get("status") != "active":
                action = "conflict"
            else:
                existing = [
                    alias
                    for alias in detail.get("aliases") or []
                    if alias.get("pn_raw") == display
                ]
                if any(alias.get("part_id") == part_id for alias in existing):
                    action = "exists"
                elif existing:
                    action = "conflict"
                else:
                    action = "create_alias"
            items.append(
                _PlanItem(
                    "S4.5",
                    action,
                    {"pn": display, "part_id": part_id, "pn_std": pn_std},
                )
            )
        return items

    # ---------------------------------------------------------------- 计划
    def _plan_items(self, shop: dict, itsp: dict) -> list[_PlanItem]:
        items: list[_PlanItem] = []
        items.append(self._plan_s1())
        items.append(self._plan_s2())
        items.extend(self._plan_s3())
        items.extend(self._plan_s4())
        items.extend(self._plan_alias_ensure())
        items.extend(self._plan_s5())
        items.append(
            _PlanItem(
                "S6",
                "pn_master_sync",
                {"detail": "调用 T4 增量同步一次；无游标时全量回读"},
            )
        )
        items.append(
            _PlanItem(
                "S7",
                "assert",
                {
                    "detail": "库存/图片守恒、link 完备性、part 唯一、itsp 增量核对",
                    "expected_created_parts": sum(
                        1 for item in items if item.step == "S4" and item.action == "create_part"
                    ),
                },
            )
        )
        return items

    def _plan_s1(self) -> _PlanItem:
        detail = self._part(D3_SOURCE_PART_ID)
        if detail["status"] == "merged":
            return _PlanItem(
                "S1",
                "skip",
                {
                    "detail": "itsp 源 part 已是墓碑",
                    "merged_into_id": detail.get("merged_into_id"),
                },
            )
        return _PlanItem(
            "S1",
            "merge_parts",
            {"source_part_id": D3_SOURCE_PART_ID, "target_part_id": D3_TARGET_PART_ID},
        )

    def _plan_s2(self) -> _PlanItem:
        with self.sessions() as session:
            real = self._product_by_norm(session, D1_REAL_PN, required=False)
            # 空壳在第一轮会停用；重跑按号码找，不再要求 catalog_active。
            shell = session.scalar(
                select(PN).where(PN.pn_norm == normalize_pn(D1_SHELL_PN))
            )
            merged_link = session.get(
                CatalogPartLink, (SOURCE_NAMESPACE, D1_MERGED_LINK_PART_ID)
            )
            target_link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, D1_TARGET_PART_ID))
            detail = {"real_product": str(real.id) if real else None}
            if real is None or shell is None or target_link is None:
                detail["problem"] = "D1 前提数据缺失"
                return _PlanItem("S2", "blocked", detail)
            if target_link.pn_id == real.id and not shell.catalog_active:
                return _PlanItem("S2", "skip", {**detail, "reason": "已完成"})
            detail.update(
                clear_link=D1_MERGED_LINK_PART_ID
                if merged_link is not None and merged_link.pn_id is not None
                else None,
                rebind_link=D1_TARGET_PART_ID
                if target_link.pn_id != real.id
                else None,
                deactivate_shell=str(shell.id) if shell.catalog_active else None,
            )
            return _PlanItem("S2", "rebind_and_deactivate", detail)

    def _plan_s3(self) -> list[_PlanItem]:
        items = []
        self.conflict_pn_ids = set()
        with self.sessions() as session:
            for display, part_id in self.d2_pairs:
                real = self._product_by_norm(session, display, required=False)
                link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, part_id))
                item = {"shop_pn": display, "part_id": part_id}
                if real is None:
                    items.append(_PlanItem("S3", "blocked", {**item, "reason": "商品不存在"}))
                    continue
                item["product_id"] = str(real.id)
                if link is not None and link.pn_id == real.id:
                    items.append(_PlanItem("S3", "skip", {**item, "reason": "已绑定"}))
                    continue
                if link is not None and link.pn_id is not None:
                    holder = session.get(PN, link.pn_id)
                    if holder is not None and not is_pure_shell(session, holder):
                        self.conflict_pn_ids.add(real.id)
                        items.append(
                            _PlanItem(
                                "S3",
                                "conflict",
                                {
                                    **item,
                                    "reason": "link 指向有库存/图片/流水的非空壳商品",
                                    "holder": holder.pn_display,
                                },
                            )
                        )
                        continue
                    item["holder"] = holder.pn_display if holder else None
                self.planned_s3_bound_ids.add(real.id)
                items.append(_PlanItem("S3", "bind_and_alias", item))
        return items

    def _plan_s4(self) -> list[_PlanItem]:
        with self.sessions() as session:
            rows = session.execute(
                select(PN.id, PN.pn_display, PN.pn_norm)
                .where(*_valid_product_conditions())
                .where(
                    ~select(CatalogPartLink.part_id)
                    .where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.status == "active",
                        CatalogPartLink.pn_id == PN.id,
                    )
                    .exists()
                )
                .order_by(PN.created_at, PN.id)
            ).all()
            items = []
            for pn_id, display, _norm in rows:
                if pn_id in self.conflict_pn_ids or pn_id in self.planned_s3_bound_ids:
                    continue
                items.append(
                    _PlanItem("S4", "create_part", {"pn": display, "product_id": str(pn_id)})
                )
            return items

    def _plan_s5(self) -> list[_PlanItem]:
        with self.sessions() as session:
            rows = session.execute(
                select(PN, CatalogPartLink.part_id)
                .join(
                    CatalogPartLink,
                    (CatalogPartLink.pn_id == PN.id)
                    & (CatalogPartLink.source_namespace == SOURCE_NAMESPACE)
                    & (CatalogPartLink.status == "active"),
                )
                .where(*_valid_product_conditions())
                .order_by(PN.created_at, PN.id)
            ).all()
            candidates = [
                (pn, part_id)
                for pn, part_id in rows
                if any(key in (pn.manual_catalog or {}) for key in (*FIELD_LABELS, "specs"))
            ]
            details = {}
            part_ids = sorted({part_id for _, part_id in candidates})
            for start in range(0, len(part_ids), 200):
                batch = self.provider.batch_get(
                    part_ids[start : start + 200], actor_user=ACTOR_USER
                )
                details.update({item["part_id"]: item for item in batch["items"]})
            items = []
            for pn, part_id in candidates:
                detail = details.get(part_id)
                if detail is None:
                    items.append(
                        _PlanItem("S5", "missing_part", {"pn": pn.pn_display, "part_id": part_id})
                    )
                    continue
                classified = self._classify_s5(session, pn, detail, {})
                if classified["writes"] or classified["conflict_rows"] or classified["forgets"]:
                    items.append(
                        _PlanItem(
                            "S5",
                            "merge_manual",
                            {
                                "pn": pn.pn_display,
                                "part_id": part_id,
                                "writes": sorted(classified["writes"]),
                                "conflicts": sorted(
                                    row[1] for row in classified["conflict_rows"]
                                ),
                            },
                        )
                    )
            return items

    # ---------------------------------------------------------------- S1–S7
    def _run_s1(self) -> None:
        detail = self._part(D3_SOURCE_PART_ID)
        rid = request_id("S1", D3_SOURCE_PART_ID)
        if detail["status"] == "merged":
            if detail.get("merged_into_id") != D3_TARGET_PART_ID:
                raise CleanseError(
                    f"itsp part {D3_SOURCE_PART_ID} 已并入 {detail.get('merged_into_id')}，"
                    f"不是 D3 目标 {D3_TARGET_PART_ID}"
                )
            self.counts["s1_skip"] += 1
            self.journal.write("S1", D3_SOURCE_PART_ID, "merge_parts", "skip_merged", rid)
        else:
            target = self._part(D3_TARGET_PART_ID)
            if target["status"] != "active":
                raise CleanseError(f"D3 目标 part {D3_TARGET_PART_ID} 不是 active")
            response = self.provider.merge_parts(
                source_part_id=D3_SOURCE_PART_ID,
                target_part_id=D3_TARGET_PART_ID,
                reason=D3_REASON,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
            self.s1_merged = True
            self.counts["s1_merge"] += 1
            self.write_count += 1
            self.journal.write(
                "S1",
                D3_SOURCE_PART_ID,
                "merge_parts",
                {"merge_log_id": response.get("merge_log_id")},
                rid,
                write=True,
            )
        with self.sessions.begin() as session:
            link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, D3_SOURCE_PART_ID))
            if link is None:
                self.counts["s1_link_missing"] += 1
                return
            if link.status == "merged" and link.merged_into_part_id == D3_TARGET_PART_ID:
                self.counts["s1_link_skip"] += 1
                return
            link.status = "merged"
            link.merged_into_part_id = D3_TARGET_PART_ID
            # 源 link 可能早已解绑（shop 已合并）：回退到快照指向该 part 的商品做审计主体。
            entity_id = link.pn_id or session.scalar(
                select(PN.id)
                .where(PN.itsp_snapshot["part_id"].as_string() == str(D3_SOURCE_PART_ID))
                .limit(1)
            )
            if entity_id is not None:
                _audit(
                    session,
                    entity_id,
                    "pn.cleanse_link_merge",
                    {
                        "step": "S1",
                        "part_id": D3_SOURCE_PART_ID,
                        "merged_into_part_id": D3_TARGET_PART_ID,
                    },
                )
            self.counts["s1_link_mirror"] += 1
            self.write_count += 1
            self.journal.write(
                "S1", D3_SOURCE_PART_ID, "mirror_link_merged", "updated", rid, write=True
            )

    def _run_s2(self) -> None:
        with self.sessions() as session:
            real = self._product_by_norm(session, D1_REAL_PN)
            shell = session.scalar(
                select(PN).where(PN.pn_norm == normalize_pn(D1_SHELL_PN))
            )
            if shell is None:
                raise CleanseError(f"找不到 D1 空壳商品: {D1_SHELL_PN}")
            shell_id = shell.id
        detail = self._part(D1_TARGET_PART_ID)
        # 1) 先解绑历史 merged link，释放 pn_id 唯一占用。
        with self.sessions.begin() as session:
            link = session.get(CatalogPartLink, (SOURCE_NAMESPACE, D1_MERGED_LINK_PART_ID))
            if link is not None and link.pn_id is not None:
                if link.pn_id != real.id:
                    raise CleanseError("part 3816 上不是 789897-001，拒绝清空")
                link.pn_id = None
                _audit(
                    session,
                    real.id,
                    "pn.cleanse_link_unbind",
                    {"step": "S2", "part_id": D1_MERGED_LINK_PART_ID, "reason": "D1 改绑前释放"},
                )
                self.counts["s2_unbind"] += 1
                self.write_count += 1
                self.journal.write(
                    "S2", D1_MERGED_LINK_PART_ID, "clear_link_pn_id", "updated", write=True
                )
            else:
                self.counts["s2_unbind_skip"] += 1
        # 2) 改绑到真实商品；若当前 holder 不是纯空壳则不动。
        with self.sessions.begin() as session:
            real = session.get(PN, real.id, with_for_update=True)
            link = session.get(
                CatalogPartLink, (SOURCE_NAMESPACE, D1_TARGET_PART_ID), with_for_update=True
            )
            if link is None:
                raise CleanseError(f"link {D1_TARGET_PART_ID} 不存在")
            if link.pn_id == real.id:
                self.counts["s2_bind_skip"] += 1
            else:
                holder = session.get(PN, link.pn_id) if link.pn_id is not None else None
                if holder is not None and not is_pure_shell(session, holder):
                    raise CleanseError(f"link {D1_TARGET_PART_ID} 指向非空壳商品，拒绝改绑")
                self._bind_link(
                    session,
                    part_id=D1_TARGET_PART_ID,
                    pn=real,
                    pn_std=detail["pn_std"],
                    version=detail.get("version"),
                    step="S2",
                    request_id_value=request_id("S2", D1_TARGET_PART_ID),
                )
                rebind_id = request_id("S2", D1_TARGET_PART_ID)
                self.journal.write(
                    "S2", D1_TARGET_PART_ID, "rebind_link", "updated", rebind_id, write=True
                )
        # 3) 停用空壳。
        with self.sessions.begin() as session:
            shell = session.get(PN, shell_id, with_for_update=True)
            if shell is not None and shell.catalog_active:
                shell.catalog_active = False
                _audit(
                    session,
                    shell.id,
                    "pn.cleanse_deactivate_shell",
                    {"step": "S2", "reason": "D1 导入空壳停用", "part_id": D1_TARGET_PART_ID},
                )
                self.deactivated_pn_ids.add(shell.id)
                self.counts["s2_deactivate"] += 1
                self.write_count += 1
                self.journal.write("S2", shell.id, "deactivate_shell", "updated", write=True)
            else:
                self.counts["s2_deactivate_skip"] += 1
        # 4) 登记 shop 写法别名。
        status = self._ensure_alias(D1_TARGET_PART_ID, D1_REAL_PN, step="S2", detail=detail)
        self.journal.write(
            "S2",
            D1_TARGET_PART_ID,
            "create_alias",
            status,
            request_id("S2-alias", D1_TARGET_PART_ID),
            write=status == "created",
        )

    def _run_s3(self) -> None:
        for display, part_id in self.d2_pairs:
            detail = self._part(part_id)
            item_key = f"S3:{part_id}"
            with self.sessions.begin() as session:
                real = self._product_by_norm(session, display)
                link = session.get(
                    CatalogPartLink, (SOURCE_NAMESPACE, part_id), with_for_update=True
                )
                if link is not None and link.pn_id == real.id:
                    outcome = "skip_bound"
                elif link is not None and link.pn_id is not None:
                    holder = session.get(PN, link.pn_id, with_for_update=True)
                    if holder is not None and not is_pure_shell(session, holder):
                        self._add_conflict(
                            real,
                            part_id,
                            "link 指向有库存/图片/流水的非空壳商品",
                            holder.pn_display,
                        )
                        outcome = "conflict"
                    else:
                        self._bind_link(
                            session,
                            part_id=part_id,
                            pn=real,
                            pn_std=detail["pn_std"],
                            version=detail.get("version"),
                            step="S3",
                            request_id_value=request_id("S3", part_id),
                        )
                        if holder is not None and holder.catalog_active:
                            holder.catalog_active = False
                            _audit(
                                session,
                                holder.id,
                                "pn.cleanse_deactivate_shell",
                                {"step": "S3", "reason": "D2 导入空壳停用", "part_id": part_id},
                            )
                            self.deactivated_pn_ids.add(holder.id)
                            self.counts["s3_deactivate"] += 1
                            self.write_count += 1
                        outcome = "rebound"
                else:
                    self._bind_link(
                        session,
                        part_id=part_id,
                        pn=real,
                        pn_std=detail["pn_std"],
                        version=detail.get("version"),
                        step="S3",
                        request_id_value=request_id("S3", part_id),
                    )
                    outcome = "bound_created" if link is None else "bound_empty"
            if outcome == "skip_bound":
                self.counts["s3_skip"] += 1
                self.journal.write("S3", item_key, "bind_link", outcome)
                # link 已绑定但可能在上轮登记别名前中断；补登记，已存在则零动作。
                alias_status = self._ensure_alias(part_id, display, step="S3", detail=detail)
                self.journal.write(
                    "S3",
                    item_key,
                    "create_alias",
                    alias_status,
                    request_id("S3-alias", part_id),
                    write=alias_status == "created",
                )
                continue
            if outcome == "conflict":
                self.journal.write("S3", item_key, "bind_link", outcome)
                continue
            self.journal.write(
                "S3", item_key, "bind_link", outcome, request_id("S3", part_id), write=True
            )
            alias_status = self._ensure_alias(part_id, display, step="S3", detail=detail)
            self.journal.write(
                "S3",
                item_key,
                "create_alias",
                alias_status,
                request_id("S3-alias", part_id),
                write=alias_status == "created",
            )
            if alias_status == "conflict":
                with self.sessions.begin() as session:
                    real = self._product_by_norm(session, display)
                    self._add_conflict(real, part_id, "别名已属于其他 part", display)

    # ---------------------------------------------------------------- S4 预检 / 裁决 / 已知近似重复
    @staticmethod
    def _read_force_create(path: Path) -> set[str]:
        """读取强制新建清单：优先含 PN 的列，否则取第一列；一行一个 PN。"""
        values: set[str] = set()
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        if not rows:
            return values
        header = [cell.strip() for cell in rows[0]]
        header_names = {"PN", "SHOP PN", "SHOP_PN", "PN号", "PN码"}
        has_header = any(cell.upper() in header_names for cell in header)
        index = 0
        if has_header:
            for position, cell in enumerate(header):
                if cell.upper() in header_names or (
                    "PN" in cell.upper() and "候选" not in cell
                ):
                    index = position
                    break
        for row in rows[1:] if has_header else rows:
            if index < len(row):
                value = row[index].strip()
                if value:
                    values.add(normalize_pn(value))
        return values

    @staticmethod
    def _read_near_dup_decisions(path: Path) -> list[dict]:
        """读取业务审核表：shop PN / 裁决 / 商品ID / 候选1-3 PN。"""
        entries: list[dict] = []
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return entries

            def pick(row, *names):
                for name in names:
                    for key, value in row.items():
                        if key and key.strip().lower() == name.lower():
                            return value
                for name in names:
                    for key, value in row.items():
                        if key and name.lower() in key.lower():
                            return value
                return None

            for row in reader:
                decision = _normalize_decision_label(_text(pick(row, "裁决")))
                if not decision:
                    continue
                entries.append(
                    {
                        "pn": _text(pick(row, "shop PN", "PN")),
                        "product_id": _text(pick(row, "商品ID")),
                        "decision": decision,
                        "candidates": {
                            str(number): _text(pick(row, f"候选{number} PN"))
                            for number in (1, 2, 3)
                        },
                    }
                )
        return entries

    def _register_near_decisions(self, entries) -> None:
        for entry in entries:
            decision = _text(entry.get("decision"))
            if not decision:
                continue
            pn = _text(entry.get("pn"))
            product_id = _text(entry.get("product_id"))
            if product_id:
                try:
                    product_id = str(UUID(product_id))
                except (ValueError, TypeError):
                    pass
            normalized = {
                "decision": decision,
                "pn": pn,
                "pn_norm": normalize_pn(pn),
                "product_id": product_id,
                "candidates": {
                    str(key): _text(value)
                    for key, value in (entry.get("candidates") or {}).items()
                },
            }
            self.near_dup_decisions.append(normalized)
            if product_id:
                self._near_decision_index[product_id] = normalized
            if pn:
                self._near_decision_index[normalize_pn(pn)] = normalized

    def _near_decision(self, pn_id, pn_norm):
        return self._near_decision_index.get(str(pn_id)) or self._near_decision_index.get(
            pn_norm
        )

    def _load_known_near_duplicates(self) -> dict[str, list[dict]]:
        """汇总上一轮近似重复：out 目录 CSV / journal + shop 审计留档。

        第二次 apply 可能换 out 目录；审计表是跨目录的持久记录，命中后直接跳过
        POST /parts，保证重复运行不再请求建号。
        """
        known: dict[str, list[dict]] = {}

        def add(key: str, candidates: list) -> None:
            if not key:
                return
            bucket = known.setdefault(key, [])
            for candidate in candidates:
                candidate = (
                    candidate
                    if isinstance(candidate, dict)
                    else {"pn_std": "", "description": "", "reason": str(candidate)}
                )
                if candidate not in bucket:
                    bucket.append(candidate)

        csv_path = self.out / "near_duplicates.csv"
        if csv_path.exists():
            try:
                with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                    for row in csv.DictReader(handle):
                        candidate = {
                            "pn_std": _text(row.get("候选PN")),
                            "description": _text(row.get("候选说明")),
                            "reason": _text(row.get("原因")) or "上一轮近似重复",
                        }
                        add(_text(row.get("商品ID")), [candidate])
                        add(normalize_pn(row.get("PN") or ""), [candidate])
            except (OSError, csv.Error, ValueError):
                pass

        journal_path = self.out / "journal.jsonl"
        if journal_path.exists():
            try:
                for line in journal_path.read_text(encoding="utf-8").splitlines():
                    record = json.loads(line)
                    if record.get("action") != "create_part":
                        continue
                    result = record.get("result")
                    if not isinstance(result, dict) or result.get("status") != "near_duplicate":
                        continue
                    candidates = result.get("candidates") or [
                        {"pn_std": "", "description": "", "reason": "上一轮近似重复"}
                    ]
                    add(_text(record.get("object")), candidates)
            except (OSError, json.JSONDecodeError, TypeError):
                pass

        with self.sessions() as session:
            recorded = session.execute(
                select(AuditLog.entity_id, AuditLog.detail).where(
                    AuditLog.action == "pn.cleanse_near_duplicate"
                )
            ).all()
        for entity_id, detail in recorded:
            detail = detail or {}
            candidates = detail.get("candidates") or [
                {"pn_std": "", "description": "", "reason": "历史近似重复"}
            ]
            add(str(entity_id), candidates)
            add(normalize_pn(detail.get("pn") or ""), candidates)
        return known

    def _known_near_candidates(self, pn_id, pn_norm):
        for key in (str(pn_id), pn_norm):
            if key and key in self.known_near_duplicates:
                return self.known_near_duplicates[key]
        return None

    def _record_near_duplicate_rows(self, pn_id, display: str, candidates) -> None:
        if not candidates:
            candidates = [{"pn_std": "", "description": "", "reason": "近似重复"}]
        for candidate in candidates:
            if not isinstance(candidate, dict):
                candidate = {"pn_std": "", "description": "", "reason": str(candidate)}
            self.near_duplicates.append(
                [
                    display,
                    str(pn_id),
                    _text(candidate.get("pn_std")),
                    _text(candidate.get("description")),
                    _text(candidate.get("reason")),
                ]
            )
        self.near_duplicate_pn_ids.add(pn_id)

    def _add_known_near_duplicate(self, pn_id, display: str, candidates) -> None:
        self._record_near_duplicate_rows(pn_id, display, candidates)
        self.counts["s4_near_duplicate_known"] += 1

    def _add_near_duplicate(self, pn_id, display: str, detail: dict, rid) -> None:
        candidates = (detail or {}).get("near_duplicates") or []
        self._record_near_duplicate_rows(pn_id, display, candidates)
        self.counts["s4_near_duplicate"] += 1
        # 持久化到 shop 审计：下一次 apply（可能换 out 目录）据此跳过重复建号请求。
        with self.sessions.begin() as session:
            _audit(
                session,
                pn_id,
                "pn.cleanse_near_duplicate",
                {
                    "step": "S4",
                    "pn": display,
                    "candidates": candidates,
                    "request_id": str(rid) if rid else None,
                },
            )

    def _lookup_checked(self, pn_raw: str) -> dict:
        try:
            return self._lookup(pn_raw)
        except PnMasterUnavailable as failure:
            raise CleanseError(f"lookup 失败 {pn_raw}: {failure}") from None

    def _bind_existing_part(
        self, pn_id, part_id: int, pn_std: str, version, rid
    ) -> str | None:
        """绑定已有 part；若它已绑定另一个有效商品则返回该商品名，避免抢占。"""
        with self.sessions.begin() as session:
            link = session.get(
                CatalogPartLink, (SOURCE_NAMESPACE, part_id), with_for_update=True
            )
            if link is not None and link.pn_id is not None and link.pn_id != pn_id:
                holder = session.get(PN, link.pn_id)
                if (
                    holder is not None
                    and holder.catalog_active
                    and holder.merged_into_id is None
                ):
                    return holder.pn_display
            pn = session.get(PN, pn_id, with_for_update=True)
            if pn is None:
                return None
            self._bind_link(
                session,
                part_id=part_id,
                pn=pn,
                pn_std=pn_std,
                version=version,
                step="S4",
                request_id_value=rid,
            )
        return None

    def _finish_existing_link(
        self, pn_id, part_id: int, pn_std: str, display: str, rid, version=None
    ) -> bool:
        holder = self._bind_existing_part(pn_id, part_id, pn_std, version, rid)
        if holder:
            self._add_conflict(
                None,
                part_id,
                "命中的 part 已绑定其他有效商品",
                holder,
                pn_id=pn_id,
                display=display,
            )
            return False
        return True

    def _finish_create_link(self, pn_id, part_id, response, forgetting, rid) -> None:
        with self.sessions.begin() as session:
            pn = session.get(PN, pn_id, with_for_update=True)
            if pn is None:
                return
            self._bind_link(
                session,
                part_id=part_id,
                pn=pn,
                pn_std=response.get("pn_std") or pn.pn_display,
                version=response.get("version"),
                step="S4",
                request_id_value=rid,
            )
            if forgetting:
                forget_manual_catalog_fields(pn, forgetting)
                refresh_catalog(session, pn)
                _audit(
                    session,
                    pn.id,
                    "pn.cleanse_manual_forget",
                    {"step": "S4", "part_id": part_id, "fields": sorted(forgetting)},
                )
                self.counts["s4_forget"] += len(forgetting)

    def _finish_created(self, pn_id, response: dict, forgetting, rid, *, forced=False):
        part_id = response["part_id"]
        if part_id not in self.before_part_ids:
            self.s4_created += 1
        self.counts["s4_create"] += 1
        self.write_count += 1
        self.journal.write(
            "S4",
            pn_id,
            "create_part",
            {
                "status": "created",
                "part_id": part_id,
                "pn_std": response.get("pn_std"),
                "forced": forced,
            },
            rid,
            write=True,
        )
        self._finish_create_link(pn_id, part_id, response, forgetting, rid)

    def _run_s4(self) -> None:
        with self.sessions() as session:
            rows = session.execute(
                select(PN.id)
                .where(*_valid_product_conditions())
                .where(
                    ~select(CatalogPartLink.part_id)
                    .where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.status == "active",
                        CatalogPartLink.pn_id == PN.id,
                    )
                    .exists()
                )
                .order_by(PN.created_at, PN.id)
            ).all()
        for (pn_id,) in rows:
            if pn_id in self.conflict_pn_ids:
                continue
            with self.sessions() as session:
                pn = session.get(PN, pn_id)
                if pn is None or not pn.catalog_active or pn.merged_into_id is not None:
                    continue
                active_link = session.scalar(
                    select(CatalogPartLink).where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.status == "active",
                        CatalogPartLink.pn_id == pn.id,
                    )
                )
                if active_link is not None:
                    continue
                display = pn.pn_display
                pn_norm = pn.pn_norm
                fields, specs, forgetting = self._build_create_payload(pn)
            if len(display) > 128:
                self._add_conflict(
                    None,
                    None,
                    "PN 超过 itsp 128 字符上限",
                    display,
                    pn_id=pn_id,
                    display=display,
                )
                continue
            decision = self._near_decision(pn_id, pn_norm)
            if decision is not None:
                self._apply_near_decision(
                    pn_id, display, pn_norm, decision, fields, specs, forgetting
                )
                continue
            # M6：先 lookup 预检，命中 active part 直接绑定，不再 POST /parts。
            lookup = self._lookup_checked(display)
            status = lookup.get("status")
            exact = lookup.get("exact") or {}
            if (
                status in {"exact", "alias"}
                and exact.get("status") == "active"
                and type(exact.get("part_id")) is int
            ):
                if self._finish_existing_link(
                    pn_id,
                    exact["part_id"],
                    exact.get("pn_std") or display,
                    display,
                    None,
                ):
                    self.counts["s4_lookup_bind"] += 1
                self.journal.write("S4", pn_id, "lookup", "bind", write=False)
                continue
            if status == "merged":
                self._add_conflict(
                    None,
                    exact.get("part_id"),
                    "lookup 命中已合并 part",
                    _text(exact.get("pn_std")),
                    pn_id=pn_id,
                    display=display,
                )
                self.journal.write("S4", pn_id, "lookup", "merged", write=False)
                continue
            if status == "ambiguous":
                self._add_conflict(
                    None,
                    None,
                    "lookup 返回多个候选",
                    "",
                    pn_id=pn_id,
                    display=display,
                )
                self.journal.write("S4", pn_id, "lookup", "ambiguous", write=False)
                continue
            # 强制新建清单覆盖历史近似重复；否则上一轮已知的近似重复直接跳过。
            known = (
                None
                if pn_norm in self.force_create
                else self._known_near_candidates(pn_id, pn_norm)
            )
            if known is not None:
                self._add_known_near_duplicate(pn_id, display, known)
                self.journal.write(
                    "S4",
                    pn_id,
                    "create_part",
                    {"status": "skip_known_near_duplicate"},
                    write=False,
                )
                continue
            rid = request_id("S4", pn_id)
            try:
                response = self.provider.create_part(
                    pn_std=display,
                    fields=fields,
                    specs=specs,
                    force=False,
                    actor_user=ACTOR_USER,
                    request_id=rid,
                )
            except PnMasterRejected as failure:
                if failure.code == "near_duplicate":
                    candidates = failure.detail.get("near_duplicates") or []
                    if pn_norm in self.force_create:
                        self._force_create_part(
                            pn_id, display, fields, specs, forgetting, candidates, rid
                        )
                    else:
                        self._add_near_duplicate(pn_id, display, failure.detail, rid)
                        self.journal.write(
                            "S4",
                            pn_id,
                            "create_part",
                            {"status": "near_duplicate", "candidates": candidates},
                            rid,
                        )
                elif failure.code == "pn_exists":
                    self._handle_pn_exists(pn_id, display, failure.detail, rid)
                else:
                    raise CleanseError(
                        f"建档被拒绝 {display}: {failure.code or failure}"
                    ) from None
                continue
            except PnMasterUnavailable as failure:
                raise CleanseError(f"建档失败 {display}: {failure}") from None
            self._finish_created(pn_id, response, forgetting, rid)
        self._check_unprocessed_near_decisions()

    def _force_create_part(
        self, pn_id, display: str, fields, specs, forgetting, candidates, rid
    ) -> None:
        """D10 / 裁决「新建」：近似重复后带 force=true 重试一次。

        重试改用自己的确定性幂等键：请求体已变，复用第一次的键会被 itsp 422。
        """
        force_rid = request_id("S4-force", pn_id)
        self.journal.write(
            "S4",
            pn_id,
            "create_part",
            {"status": "force_retry", "candidates": candidates},
            rid,
            write=False,
        )
        try:
            response = self.provider.create_part(
                pn_std=display,
                fields=fields,
                specs=specs,
                force=True,
                actor_user=ACTOR_USER,
                request_id=force_rid,
            )
        except PnMasterRejected as failure:
            if failure.code == "pn_exists":
                self._handle_pn_exists(pn_id, display, failure.detail, force_rid)
            elif failure.code == "near_duplicate":
                self._add_near_duplicate(pn_id, display, failure.detail, force_rid)
                self.journal.write(
                    "S4",
                    pn_id,
                    "create_part",
                    {"status": "force_near_duplicate"},
                    force_rid,
                )
            else:
                raise CleanseError(
                    f"强制建档被拒绝 {display}: {failure.code or failure}"
                ) from None
            return
        except PnMasterUnavailable as failure:
            raise CleanseError(f"强制建档失败 {display}: {failure}") from None
        self.counts["s4_force_create"] += 1
        self._finish_created(pn_id, response, forgetting, force_rid, forced=True)

    def _handle_pn_exists(self, pn_id, display: str, detail, rid) -> None:
        lookup = self._lookup_checked(display)
        exact = lookup.get("exact") or {}
        status = lookup.get("status")
        exact_is_active = (
            status in {"exact", "alias"}
            and type(exact.get("part_id")) is int
            and exact.get("status") == "active"
        )
        if exact_is_active:
            if self._finish_existing_link(
                pn_id, exact["part_id"], exact.get("pn_std") or display, display, rid
            ):
                self.counts["s4_pn_exists_bind"] += 1
            self.journal.write(
                "S4", pn_id, "create_part", "pn_exists_bind", rid, write=False
            )
            return
        if detail.get("status") == "active" and type(detail.get("part_id")) is int:
            if self._finish_existing_link(pn_id, detail["part_id"], display, display, rid):
                self.counts["s4_pn_exists_bind"] += 1
            self.journal.write(
                "S4", pn_id, "create_part", "pn_exists_bind", rid, write=False
            )
            return
        self.counts["s4_pn_exists_tombstone"] += 1
        self._add_conflict(
            None,
            detail.get("part_id"),
            "itsp 已存在同名墓碑，未绑定",
            display,
            pn_id=pn_id,
            display=display,
        )
        self.journal.write("S4", pn_id, "create_part", "pn_exists_tombstone", rid)

    def _apply_near_decision(
        self, pn_id, display: str, pn_norm: str, decision: dict, fields, specs, forgetting
    ) -> None:
        self._mark_decision_processed(pn_id, decision)
        text = _normalize_decision_label(_text(decision.get("decision")))
        if text == "新建":
            rid = request_id("S4-decision-new", pn_id)
            self.journal.write(
                "S4",
                pn_id,
                "apply_near_decision",
                {"status": "force_create", "decision": text},
                rid,
                write=False,
            )
            try:
                response = self.provider.create_part(
                    pn_std=display,
                    fields=fields,
                    specs=specs,
                    force=True,
                    actor_user=ACTOR_USER,
                    request_id=rid,
                )
            except PnMasterRejected as failure:
                if failure.code == "pn_exists":
                    self._add_conflict(
                        None,
                        failure.detail.get("part_id"),
                        "裁决新建但 itsp 已存在同名 part",
                        "",
                        pn_id=pn_id,
                        display=display,
                    )
                elif failure.code == "near_duplicate":
                    self._add_conflict(
                        None,
                        None,
                        "裁决新建仍被 itsp 判定近似重复",
                        "",
                        pn_id=pn_id,
                        display=display,
                    )
                else:
                    raise CleanseError(
                        f"裁决新建被拒绝 {display}: {failure.code or failure}"
                    ) from None
                return
            except PnMasterUnavailable as failure:
                raise CleanseError(f"裁决新建失败 {display}: {failure}") from None
            self.counts["s4_near_decision_create"] += 1
            self._finish_created(pn_id, response, forgetting, rid, forced=True)
            return

        if text in {"候选1", "候选2", "候选3"}:
            target = _text((decision.get("candidates") or {}).get(text[-1]))
            source = text
        else:
            target = text
            source = "其他已有PN"
        if not target:
            self._add_conflict(
                None,
                None,
                f"裁决 {source} 没有给出目标 PN",
                "",
                pn_id=pn_id,
                display=display,
            )
            self.journal.write(
                "S4",
                pn_id,
                "apply_near_decision",
                {"status": "missing_target", "decision": text},
                write=False,
            )
            return
        lookup = self._lookup_checked(target)
        exact = lookup.get("exact") or {}
        status = lookup.get("status")
        if (
            status not in {"exact", "alias"}
            or exact.get("status") != "active"
            or type(exact.get("part_id")) is not int
        ):
            self._add_conflict(
                None,
                exact.get("part_id"),
                f"裁决目标 {target} 未命中 active part",
                "",
                pn_id=pn_id,
                display=display,
            )
            self.journal.write(
                "S4",
                pn_id,
                "apply_near_decision",
                {"status": "target_not_found", "decision": text, "target": target},
                write=False,
            )
            return
        part_id = exact["part_id"]
        try:
            detail = self._part(part_id)
        except CleanseError:
            self._add_conflict(
                None,
                part_id,
                f"裁决目标 {target} 的 part 读取失败",
                "",
                pn_id=pn_id,
                display=display,
            )
            return
        for alias in detail.get("aliases") or []:
            if alias.get("pn_raw") == display and alias.get("part_id") != part_id:
                self._add_conflict(
                    None,
                    part_id,
                    "shop 写法别名已属于其他 part",
                    _text(alias.get("pn_std")),
                    pn_id=pn_id,
                    display=display,
                )
                return
        if not self._finish_existing_link(
            pn_id,
            part_id,
            exact.get("pn_std") or target,
            display,
            None,
            detail.get("version"),
        ):
            return
        alias_status = self._ensure_alias(part_id, display, step="S4", detail=detail)
        if alias_status == "conflict":
            self._add_conflict(
                None,
                part_id,
                "别名已属于其他 part",
                target,
                pn_id=pn_id,
                display=display,
            )
        self.counts["s4_near_decision_bind"] += 1
        self.journal.write(
            "S4",
            pn_id,
            "apply_near_decision",
            {"status": "bound", "decision": text, "target": target, "part_id": part_id},
            write=True,
        )

    def _mark_decision_processed(self, pn_id, decision: dict) -> None:
        self._decision_processed.add(str(pn_id))
        if decision.get("product_id"):
            self._decision_processed.add(str(decision["product_id"]))
        if decision.get("pn_norm"):
            self._decision_processed.add(str(decision["pn_norm"]))

    def _check_unprocessed_near_decisions(self) -> None:
        """裁决表里没有落到候选循环的条目：商品不存在/已停用或已被其他流程处理。"""
        for entry in self.near_dup_decisions:
            with self.sessions() as session:
                pn = None
                product_id = _text(entry.get("product_id"))
                if product_id:
                    try:
                        pn = session.get(PN, UUID(product_id))
                    except (ValueError, TypeError):
                        pn = None
                if pn is None and entry.get("pn_norm"):
                    pn = session.scalar(
                        select(PN).where(PN.pn_norm == entry["pn_norm"])
                    )
                if pn is None:
                    self._add_conflict(
                        None,
                        None,
                        "裁决对应的 shop 商品不存在",
                        "",
                        display=entry.get("pn") or product_id or "未知 PN",
                    )
                    continue
                keys = {str(pn.id), str(entry.get("product_id") or ""), entry.get("pn_norm")}
                if keys & self._decision_processed:
                    continue
                has_link = session.scalar(
                    select(CatalogPartLink.part_id).where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.status == "active",
                        CatalogPartLink.pn_id == pn.id,
                    )
                )
                if has_link is not None:
                    continue
                self._add_conflict(
                    pn,
                    None,
                    "裁决未执行（商品已停用/合并或不在候选集）",
                    "",
                )

    def _build_create_payload(self, pn: PN) -> tuple[dict, dict, list[str]]:
        fields, specs, forgetting = {}, {}, []
        sources = pn.field_sources or {}
        for shop_key, itsp_key in SHOP_FIELD_TO_ITSP.items():
            source = (sources.get(shop_key) or {}).get("source")
            if source not in EXPORTABLE_SOURCES:
                continue
            value = (sources.get(shop_key) or {}).get("value")
            if value is None:
                value = getattr(pn, shop_key)
            text = _text(value)
            if not text:
                continue
            limit = FIELD_LIMITS.get(itsp_key)
            if limit is not None and len(text) > limit:
                self.counts["s4_field_too_long"] += 1
                continue
            fields[itsp_key] = text
            manual_value = (pn.manual_catalog or {}).get(shop_key)
            if manual_value is not None and _text(manual_value) == text:
                forgetting.append(shop_key)
        for name, value in (pn.specs or {}).items():
            source = (sources.get(f"specs.{name}") or {}).get("source")
            if source not in EXPORTABLE_SOURCES:
                continue
            key = itsp_spec_key(name)
            text = _text(value)
            if key is None or key not in ITSP_SPEC_UNITS or not text or len(text) > 128:
                self.counts["s4_spec_local_only"] += 1
                continue
            specs[key] = {"value": text, "unit": None, "numeric_value": None}
            manual_specs = (pn.manual_catalog or {}).get("specs") or {}
            if name in manual_specs and _text(manual_specs[name]) == text:
                forgetting.append(f"specs.{name}")
        return fields, normalize_spec_units(specs), forgetting

    def _run_s5(self, decisions: dict) -> None:
        with self.sessions() as session:
            rows = session.execute(
                select(PN.id, CatalogPartLink.part_id)
                .join(
                    CatalogPartLink,
                    (CatalogPartLink.pn_id == PN.id)
                    & (CatalogPartLink.source_namespace == SOURCE_NAMESPACE)
                    & (CatalogPartLink.status == "active"),
                )
                .where(*_valid_product_conditions())
                .order_by(PN.created_at, PN.id)
            ).all()
            candidates = []
            for pn_id, part_id in rows:
                pn = session.get(PN, pn_id)
                manual = pn.manual_catalog or {}
                if any(key in manual for key in (*FIELD_LABELS, "specs")):
                    candidates.append((pn_id, part_id))
        for start in range(0, len(candidates), 200):
            chunk = candidates[start : start + 200]
            details = self.provider.batch_get(
                sorted({part_id for _, part_id in chunk}), actor_user=ACTOR_USER
            )
            by_part = {item["part_id"]: item for item in details["items"]}
            for pn_id, part_id in chunk:
                detail = by_part.get(part_id)
                if detail is None:
                    self.counts["s5_missing_part"] += 1
                    continue
                self._apply_s5(pn_id, part_id, detail, decisions)

    def _classify_s5(self, session, pn: PN, detail: dict, decisions: dict) -> dict:
        """把人工字段分类为 write/forget/conflict；决策优先。"""
        manual = pn.manual_catalog or {}
        base = self._lock_context(pn, detail)
        writes: dict[str, str] = {}
        write_forgets: list[str] = []
        specs: dict[str, str] = {}
        spec_forgets: list[str] = []
        forgets: list[str] = []
        conflict_rows: list[tuple] = []
        for shop_key in FIELD_LABELS:
            if shop_key not in manual:
                continue
            value = _text(manual.get(shop_key))
            itsp_value = self._itsp_field_value(detail, shop_key)
            decision = self._decision(decisions, pn, detail, shop_key)
            if decision:
                if decision == "itsp":
                    forgets.append(shop_key)
                else:
                    writes[shop_key] = decision if decision != "shop" else value
                    write_forgets.append(shop_key)
                continue
            if value == "":
                # 人工清空不作为自动覆盖依据；itsp 非空时转人工确认。
                if _text(itsp_value):
                    conflict_rows.append(
                        (
                            detail.get("pn_std") or pn.pn_display,
                            self._manual_conflict_label(shop_key),
                            itsp_value,
                            "",
                            "shop 人工清空、itsp 有值，未自动覆盖",
                        )
                    )
                else:
                    forgets.append(shop_key)
                continue
            if _text(itsp_value) == value:
                # 锁定且同值只需移除本地；未锁定的同值也要 PATCH，把 shop 人工值
                # 在 itsp 落成 locked，避免下次导入覆盖。
                if base["locked"](shop_key):
                    forgets.append(shop_key)
                else:
                    writes[shop_key] = value
                    write_forgets.append(shop_key)
            elif _text(itsp_value) and base["locked"](shop_key):
                conflict_rows.append(
                    (
                        detail.get("pn_std") or pn.pn_display,
                        self._manual_conflict_label(shop_key),
                        itsp_value,
                        value,
                        "itsp 已锁定或无法确认锁定状态，未自动覆盖",
                    )
                )
            else:
                writes[shop_key] = value
                write_forgets.append(shop_key)
        manual_specs = manual.get("specs") if isinstance(manual.get("specs"), dict) else {}
        for name, value in manual_specs.items():
            key = itsp_spec_key(name)
            if key is None or key not in ITSP_SPEC_UNITS:
                continue
            text = _text(value)
            if not text or len(text) > 128:
                continue
            current = (detail.get("specs") or {}).get(key)
            current_value = _text((current or {}).get("value")) if isinstance(current, dict) else ""
            decision = self._decision(decisions, pn, detail, f"specs.{name}") or self._decision(
                decisions, pn, detail, name
            )
            if decision:
                if decision == "itsp":
                    forgets.append(f"specs.{name}")
                else:
                    specs[key] = decision if decision != "shop" else text
                    spec_forgets.append(f"specs.{name}")
                continue
            if current_value == text:
                if (current or {}).get("source") == "manual":
                    forgets.append(f"specs.{name}")
                else:
                    specs[key] = text
                    spec_forgets.append(f"specs.{name}")
            elif current_value and (current or {}).get("source") == "manual":
                conflict_rows.append(
                    (
                        detail.get("pn_std") or pn.pn_display,
                        self._manual_conflict_label(f"specs.{name}"),
                        current_value,
                        text,
                        "itsp 已有不同的人工参数，未自动覆盖",
                    )
                )
            else:
                specs[key] = text
                spec_forgets.append(f"specs.{name}")
        return {
            "writes": writes,
            "write_forgets": write_forgets,
            "specs": specs,
            "spec_forgets": spec_forgets,
            "forgets": forgets,
            "conflict_rows": conflict_rows,
            "locked_known": base["known"],
        }

    def _lock_context(self, pn: PN, detail: dict) -> dict:
        """返回 locked(field)。

        新契约在 PartDetail 返回 locked_fields；旧 itsp 没有该键时按第一轮的保守
        口径全部视为已锁定，只写空值，避免覆盖无法确认的人工值。
        """
        locked_fields = detail.get("locked_fields")
        known = isinstance(locked_fields, list)
        locked = set(locked_fields or []) if known else set()

        def is_locked(shop_key: str) -> bool:
            if not known:
                return True
            itsp_key = SHOP_FIELD_TO_ITSP.get(shop_key, shop_key)
            if shop_key == "summary":
                return "summary" in locked or "description" in locked
            return itsp_key in locked

        return {"locked": is_locked, "known": known}

    def _itsp_field_value(self, detail: dict, shop_key: str, base: dict | None = None):
        fields = detail.get("fields") or {}
        if shop_key != "summary":
            return fields.get(SHOP_FIELD_TO_ITSP[shop_key])
        value = fields.get("summary")
        if _text(value):
            return value
        # 与 snapshot_fields 的投影一致：summary 为空时用 description 参与比较。
        return fields.get("description")

    def _decision(self, decisions: dict, pn: PN, detail: dict, field_key: str):
        keys = {
            (normalize_pn(detail.get("pn_std")), field_key),
            (normalize_pn(pn.pn_display), field_key),
        }
        for key in keys:
            if key in decisions:
                return decisions[key]
        return None

    def _apply_s5(self, pn_id, part_id, detail: dict, decisions: dict) -> None:
        with self.sessions() as session:
            pn = session.get(PN, pn_id)
            if pn is None:
                return
            classified = self._classify_s5(session, pn, detail, decisions)
        if not classified["locked_known"]:
            self.counts["s5_locked_fields_missing"] += 1
        writes = classified["writes"]
        specs = classified["specs"]
        forgets = list(dict.fromkeys(classified["forgets"]))
        conflict_rows = classified["conflict_rows"]
        version = detail["version"]
        rid_fields = request_id("S5-fields", pn_id)
        rid_specs = request_id("S5-specs", pn_id)
        wrote_fields = False
        if writes:
            payload = {SHOP_FIELD_TO_ITSP[key]: value for key, value in writes.items()}
            response = self._patch_with_retry(part_id, version, payload, rid_fields)
            version = response["version"]
            wrote_fields = True
            forgets.extend(classified["write_forgets"])
            self.counts["s5_field_write"] += len(writes)
            self.write_count += len(writes)
        if specs:
            merged = self._merge_spec_payload(detail, specs)
            response = self._put_specs_with_retry(part_id, version, merged, rid_specs)
            version = response["version"]
            forgets.extend(classified["spec_forgets"])
            self.counts["s5_spec_write"] += len(specs)
            self.write_count += len(specs)
        forgets = list(dict.fromkeys(forgets))
        if wrote_fields or specs or forgets:
            with self.sessions.begin() as session:
                pn = session.get(PN, pn_id, with_for_update=True)
                if pn is None:
                    return
                if forgets:
                    forget_manual_catalog_fields(pn, forgets)
                    refresh_catalog(session, pn)
                    self.counts["s5_forget"] += len(forgets)
                    self.write_count += len(forgets)
                _audit(
                    session,
                    pn.id,
                    "pn.cleanse_manual_merge",
                    {
                        "step": "S5",
                        "part_id": part_id,
                        "fields": {SHOP_FIELD_TO_ITSP[key]: value for key, value in writes.items()},
                        "specs": sorted(specs),
                        "forgot": sorted(forgets),
                        "itsp_version": version,
                        "request_id": str(rid_fields if wrote_fields else rid_specs),
                    },
                )
            self.journal.write(
                "S5",
                pn_id,
                "merge_manual",
                {"part_id": part_id, "fields": sorted(writes), "specs": sorted(specs)},
                rid_fields if wrote_fields else rid_specs,
                write=True,
            )
        else:
            self.journal.write("S5", pn_id, "merge_manual", "skip", write=False)
        for pn_std, label, itsp_value, shop_value, note in conflict_rows:
            self.manual_conflicts.append(
                [
                    len(self.manual_conflicts) + 1,
                    pn_std,
                    label,
                    itsp_value if itsp_value is not None else "",
                    shop_value,
                    "",
                    note,
                ]
            )
            self.counts["s5_conflict"] += 1

    def _patch_with_retry(self, part_id, version, payload, rid):
        try:
            return self.provider.patch_part(
                part_id,
                baseline_version=version,
                fields=payload,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
        except PnMasterConflict:
            fresh = self._part(part_id)
            return self.provider.patch_part(
                part_id,
                baseline_version=fresh["version"],
                fields=payload,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
        except PnMasterRejected as failure:
            raise CleanseError(f"PATCH part {part_id} 被拒绝: {failure}") from None

    def _put_specs_with_retry(self, part_id, version, payload, rid):
        try:
            return self.provider.put_specs(
                part_id,
                baseline_version=version,
                specs=payload,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
        except PnMasterConflict:
            fresh = self._part(part_id)
            return self.provider.put_specs(
                part_id,
                baseline_version=fresh["version"],
                specs=payload,
                actor_user=ACTOR_USER,
                request_id=rid,
            )
        except PnMasterRejected as failure:
            raise CleanseError(f"PUT specs part {part_id} 被拒绝: {failure}") from None

    def _merge_spec_payload(self, detail: dict, specs: dict[str, str]) -> dict:
        payload = {}
        for key, item in (detail.get("specs") or {}).items():
            if not isinstance(item, dict) or item.get("source") != "manual":
                continue
            if item.get("value") is None:
                continue
            payload[key] = {
                "value": str(item["value"]),
                "unit": item.get("unit"),
                "numeric_value": item.get("numeric_value"),
            }
        for key, value in specs.items():
            payload[key] = {"value": value, "unit": None, "numeric_value": None}
        return normalize_spec_units(payload)

    def _manual_conflict_label(self, field_key: str) -> str:
        if field_key.startswith("specs."):
            return f"参数：{field_key[6:]}"
        return FIELD_LABELS.get(field_key, field_key)

    def _shop_value(self, pn: PN, field_key: str) -> str:
        manual = pn.manual_catalog or {}
        if field_key.startswith("specs."):
            return _text((manual.get("specs") or {}).get(field_key[6:]))
        return _text(manual.get(field_key))

    def _add_conflict(
        self,
        pn,
        part_id,
        reason: str,
        holder: str = "",
        *,
        pn_id=None,
        display: str | None = None,
    ) -> None:
        product_id = pn.id if pn is not None else pn_id
        display = pn.pn_display if pn is not None else (display or str(product_id))
        self.conflicts.append(
            [display, str(product_id) if product_id else "", part_id or "", reason, holder]
        )
        if product_id is not None:
            self.conflict_pn_ids.add(product_id)
        self.counts["conflict"] += 1

    def _run_s6(self) -> None:
        result = run_sync(
            self.sessions,
            self.settings,
            provider=self.provider,
            actor_user=ACTOR_USER,
        )
        status = result.get("status")
        self.journal.write("S6", "pn-master-sync", "run_sync", result)
        self.counts["s6_" + str(status)] += 1
        if status not in {"completed", "current"}:
            raise CleanseError(f"PN 主数据同步未完成: {status} {result.get('error') or ''}")

    # ---------------------------------------------------------------- S7 断言
    def _assert(self, after: dict, itsp_after: dict) -> None:
        def check(name: str, ok: bool, detail: str) -> None:
            self.assertions.append((name, ok, detail))

        before = self.before_payload
        for grade in ("good", "bad"):
            check(
                f"{grade} 库存合计不变",
                before["shop"]["stock"].get(grade, 0) == after["shop"]["stock"].get(grade, 0),
                f"{before['shop']['stock'].get(grade, 0)} → {after['shop']['stock'].get(grade, 0)}",
            )
        check(
            "图片按 status 计数不变",
            before["shop"]["images"] == after["shop"]["images"],
            f"{before['shop']['images']} → {after['shop']['images']}",
        )

        with self.sessions() as session:
            rows = session.execute(
                select(PN.id, PN.pn_display)
                .where(*_valid_product_conditions())
                .order_by(PN.created_at, PN.id)
            ).all()
            unhandled = []
            for pn_id, display in rows:
                if pn_id in self.near_duplicate_pn_ids or pn_id in self.conflict_pn_ids:
                    continue
                has_link = session.scalar(
                    select(CatalogPartLink.part_id).where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.status == "active",
                        CatalogPartLink.pn_id == pn_id,
                    )
                )
                if has_link is None:
                    unhandled.append(display)
            check(
                "每个有效商品有 active link 或已进人工清单",
                not unhandled,
                f"遗漏 {len(unhandled)} 个: {unhandled[:5]}",
            )

            duplicates = session.execute(
                select(CatalogPartLink.part_id, func.count(CatalogPartLink.pn_id))
                .join(PN, PN.id == CatalogPartLink.pn_id)
                .where(*_valid_product_conditions())
                .where(CatalogPartLink.status == "active")
                .group_by(CatalogPartLink.part_id)
                .having(func.count(CatalogPartLink.pn_id) > 1)
            ).all()
            check("没有两个有效商品绑定同一 part", not duplicates, str(duplicates[:5]))

            bad_now = {
                part_id
                for part_id in session.scalars(
                    select(CatalogPartLink.part_id)
                    .join(PN, PN.id == CatalogPartLink.pn_id)
                    .where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.pn_id.is_not(None),
                        (PN.catalog_active.is_(False)) | (PN.merged_into_id.is_not(None)),
                    )
                )
            }
            new_bad = bad_now - set(before["shop"]["links_to_inactive_parts"])
            check(
                "没有新增指向停用/合并商品的 link",
                not new_bad,
                f"新增 {sorted(new_bad)[:5]}；存量 D6 异常 "
                f"{len(before['shop']['links_to_inactive_parts'])} 条保留待核",
            )
            deactivated_bound = [
                str(pn_id)
                for pn_id in self.deactivated_pn_ids
                if session.scalar(
                    select(CatalogPartLink.part_id).where(
                        CatalogPartLink.source_namespace == SOURCE_NAMESPACE,
                        CatalogPartLink.pn_id == pn_id,
                    )
                )
            ]
            check("本轮停用的空壳均已解绑", not deactivated_bound, str(deactivated_bound[:5]))

        total_before = before["itsp"]["active"] + before["itsp"]["merged"]
        total_after = itsp_after["active"] + itsp_after["merged"]
        created = total_after - total_before
        merges = itsp_after["merged"] - before["itsp"]["merged"]
        expected_merges = 1 if self.s1_merged else 0
        check(
            "itsp 新建 part 数 = S4 成功数",
            created == self.s4_created,
            f"新建 {created}，S4 成功 {self.s4_created}",
        )
        check(
            "itsp 合并只多了 S1 那一条",
            merges == expected_merges,
            f"merged 增量 {merges}，本轮 S1 合并 {expected_merges}",
        )
        check(
            "itsp active 增量自洽",
            itsp_after["active"] - before["itsp"]["active"] == created - merges,
            f"active {before['itsp']['active']} → {itsp_after['active']}",
        )
        failures = [f"{name}: {detail}" for name, ok, detail in self.assertions if not ok]
        if failures:
            raise CleanseAssertionError(failures)

    # ---------------------------------------------------------------- 报告
    def _render_plan_report(self, before: dict, items: list[_PlanItem]) -> str:
        lines = [
            "# PN 主数据清洗计划（plan，只读）",
            "",
            f"- 生成时间：{before['generated_at']}",
            f"- shop 有效商品：{before['shop']['valid_products']}",
            "- 库存：好 "
            f"{before['shop']['stock'].get('good', 0)} / 坏 "
            f"{before['shop']['stock'].get('bad', 0)}",
            f"- itsp：active {before['itsp']['active']} / merged "
            f"{before['itsp']['merged']} / 别名 {before['itsp']['aliases']}",
            "",
            "## 计划步骤",
            "",
            "| 步骤 | 动作 | 数量 |",
            "|---|---|---|",
        ]
        counts = Counter((item.step, item.action) for item in items)
        for (step, action), count in sorted(counts.items()):
            lines.append(f"| {step} | {action} | {count} |")
        lines += ["", "## 明细", ""]
        for item in items:
            if item.step in {"S4"} and item.action == "create_part":
                continue
            detail = json.dumps(item.detail, ensure_ascii=False)
            lines.append(f"- **{item.step}** `{item.action}` {detail}")
        s4 = [item for item in items if item.step == "S4"]
        lines.append(f"- **S4** 待建档 {len(s4)} 个（明细见 plan.json）")
        return "\n".join(lines) + "\n"

    def _render_apply_report(self, before: dict, after: dict) -> str:
        lines = [
            "# PN 主数据清洗报告（apply）",
            "",
            f"- 生成时间：{now_utc().isoformat()}",
            f"- 本步成功写操作：{self.write_count}",
            "",
            "## 前后快照",
            "",
            "| 指标 | before | after |",
            "|---|---|---|",
            f"| shop 有效商品 | {before['shop']['valid_products']} | "
            f"{after['shop']['valid_products']} |",
            f"| 好件库存 | {before['shop']['stock'].get('good', 0)} | "
            f"{after['shop']['stock'].get('good', 0)} |",
            f"| 坏件库存 | {before['shop']['stock'].get('bad', 0)} | "
            f"{after['shop']['stock'].get('bad', 0)} |",
            f"| 图片计数 | {before['shop']['images']} | {after['shop']['images']} |",
            f"| link active/merged | {before['shop']['links']} | {after['shop']['links']} |",
            f"| itsp active/merged | {before['itsp']['active']}/{before['itsp']['merged']} | "
            f"{after['itsp']['active']}/{after['itsp']['merged']} |",
            f"| itsp 别名 | {before['itsp']['aliases']} | {after['itsp']['aliases']} |",
            "",
            "## 步骤计数",
            "",
            "| 步骤 | 计数 |",
            "|---|---|",
        ]
        for key, value in sorted(self.counts.items()):
            lines.append(f"| {key} | {value} |")
        if self.counts.get("s5_locked_fields_missing"):
            lines += [
                "",
                "> ⚠️ 兼容提示："
                f"{self.counts['s5_locked_fields_missing']} 个 part 的 PartDetail 没有 "
                "locked_fields（旧 itsp），S5 按保守口径全部视为已锁定。",
            ]
        lines += [
            "",
            "## 人工清单",
            "",
            f"- `near_duplicates.csv`：{len(self.near_duplicates)} 行",
            f"- `conflicts.csv`：{len(self.conflicts)} 行",
            f"- `manual_conflicts.csv`：{len(self.manual_conflicts)} 行",
            "",
            "## 断言",
            "",
        ]
        for name, ok, detail in self.assertions:
            mark = "✅" if ok else "❌"
            lines.append(f"- {mark} {name}：{detail}")
        return "\n".join(lines) + "\n"

    def _render_failure_report(self, failure: Exception) -> str:
        lines = [
            "# PN 主数据清洗报告（apply，失败）",
            "",
            f"- 生成时间：{now_utc().isoformat()}",
            f"- **❌ 失败**：{type(failure).__name__}: {failure}",
            f"- 本步成功写操作：{self.write_count}",
            "",
            "## 步骤计数",
            "",
            "| 步骤 | 计数 |",
            "|---|---|",
        ]
        for key, value in sorted(self.counts.items()):
            lines.append(f"| {key} | {value} |")
        if isinstance(failure, CleanseAssertionError):
            lines += ["", "## 断言失败", ""]
            for message in failure.failures:
                lines.append(f"- **❌ {message}**")
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------------- 决策 CSV
    @staticmethod
    def _read_decisions(path: Path) -> dict:
        result = {}
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return result
            def pick(row, *needles):
                for key, value in row.items():
                    if key and any(needle in key for needle in needles):
                        return value
                return None

            for row in reader:
                pn = _text(pick(row, "PN"))
                field = _text(pick(row, "字段"))
                decision = _text(pick(row, "裁决"))
                if not pn or not field or not decision:
                    continue
                result[(normalize_pn(pn), _normalize_field_label(field))] = decision
        return result


def _normalize_field_label(label: str) -> str:
    text = label.strip()
    aliases = {
        "描述": "summary",
        "简介": "summary",
        "summary": "summary",
        "description": "summary",
        "品牌": "brand",
        "brand": "brand",
        "制造商": "manufacturer",
        "manufacturer": "manufacturer",
        "一级品类": "category_major",
        "品类": "category_major",
        "category_major": "category_major",
        "二级品类": "category_minor",
        "category_minor": "category_minor",
    }
    if text in aliases:
        return aliases[text]
    if text.startswith("参数") and (":" in text or "：" in text):
        name = text.split(":", 1)[-1].split("：", 1)[-1].strip()
        return f"specs.{name}"
    if text.startswith("specs."):
        return text
    return text


def main(
    argv=None,
    *,
    settings: Settings | None = None,
    database: Database | None = None,
    provider=None,
) -> int:
    parser = argparse.ArgumentParser(description="PN 主数据清洗（plan 只读 / apply 执行）")
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--decisions", type=Path, help="已填写裁决列的 manual_conflicts CSV")
    parser.add_argument(
        "--force-create", type=Path, help="追加强制新建的 shop PN 清单 CSV（D10 默认仍生效）"
    )
    parser.add_argument(
        "--near-dup-decisions", type=Path, help="近似重复人工审核裁决 CSV"
    )
    args = parser.parse_args(argv)

    owns_database = database is None
    settings = settings or get_settings()
    database = database or Database(settings)
    try:
        provider = provider or build_pn_master_client(settings)
        runner = PnCleanse(database.sessions, settings, provider, Path(args.out))
        if args.command == "plan":
            result = runner.plan()
            # 计划明细写 plan.json；stdout 只回执汇总，避免上千行 JSON。
            result = {
                "status": "planned",
                "steps": len(result["steps"]),
                "out": str(args.out),
            }
        else:
            result = runner.apply(
                decisions=args.decisions,
                near_dup_decisions=args.near_dup_decisions,
                force_create=args.force_create,
            )
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    except CleanseAssertionError as failure:
        print(f"S7 断言失败：{failure}", file=sys.stderr)
        return 1
    except (CleanseError, PnMasterUnavailable) as failure:
        print(f"清洗失败：{failure}", file=sys.stderr)
        return 1
    finally:
        if owns_database:
            database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
