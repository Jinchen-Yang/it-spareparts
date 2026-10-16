"""D-36 目录导入：身份镜像、墓碑、改名、冲突留档与契约分页语义。"""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.catalog_import_models import (
    CatalogImportRun,
    CatalogImportState,
    CatalogPartLink,
)
from app.catalog_task_models import CatalogTask
from app.config import Settings
from app.models import PN, SKU, AgentJob, StockTxn, User, now_utc
from app.services.catalog_import import ACTOR_USERNAME, conflict_report, run_import
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog
from app.worker import run_once

pytestmark = pytest.mark.postgres


def item(part_id, pn, status="active", **extra):
    return {
        "partId": part_id,
        "pnStd": pn,
        "status": status,
        "mergedIntoId": extra.pop("merged_into", None),
        "mergedIntoPnStd": None,
        "machineOrPart": "整机",
        "description": f"{pn} 的主数据描述",
        "brand": "新华三",
        "categoryMajor": "内存",
        "categoryMinor": None,
        "unit": "个",
        "needsReview": False,
        "isExcluded": False,
        "lockedFields": [],
        "updatedAt": "2026-10-16T00:00:00Z",
        "specs": [{"key": "capacity", "value": "32", "unit": "GB", "source": "手册"}],
        **extra,
    }


def envelope(items, has_more=False, next_cursor=None):
    return {
        "schemaVersion": 1,
        "items": items,
        "hasMore": has_more,
        # 契约：非空页 nextCursor 恒非空（即使 hasMore=false）；空页为 null。
        "nextCursor": next_cursor
        if next_cursor is not None
        else (f"c{len(items)}" if items else None),
    }


class ListProvider:
    """按脚本出页并记录请求；没有脚本时返回结束空页。"""

    def __init__(self, pages=()):
        self.pages = list(pages)
        self.requests = []

    def list_parts(self, cursor, limit):
        self.requests.append((cursor, limit))
        if self.pages:
            return self.pages.pop(0)
        return envelope([])


def import_settings(**overrides):
    return Settings(app_env="test", **overrides)


def count(database, *entities):
    with database.sessions() as session:
        return session.scalar(select(func.count()).select_from(*entities))


def state_of(database):
    with database.sessions() as session:
        return session.get(CatalogImportState, "itsp")


def link_map(database):
    with database.sessions() as session:
        rows = session.scalars(select(CatalogPartLink)).all()
        return {row.part_id: (row.pn_id, row.status, row.merged_into_part_id) for row in rows}


def run_full(database, provider, **overrides):
    return run_import(database.sessions, import_settings(**overrides), provider=provider)


def test_first_full_pass_creates_zero_stock_products_with_links(postgres_database):
    provider = ListProvider(
        [
            envelope(
                [item(1, "IMP-A1"), item(2, "IMP-B1", needsReview=True, isExcluded=True)],
                has_more=True,
            ),
            envelope([item(3, "IMP-C1")], has_more=False, next_cursor="tail"),
        ]
    )
    result = run_full(postgres_database, provider, catalog_import_page_size=2)
    assert result["status"] == "completed" and result["mode"] == "full"
    assert result["created_count"] == 3 and result["pages"] == 2
    assert provider.requests == [(None, 2), ("c2", 2)]
    assert count(postgres_database, PN) == 3
    assert count(postgres_database, SKU) == 6
    # 零库存：不写数量流水，不排研究任务或资料待办。
    assert count(postgres_database, StockTxn) == 0
    assert count(postgres_database, AgentJob) == 0
    assert count(postgres_database, CatalogTask) == 0
    with postgres_database.sessions() as session:
        actor = session.scalar(select(User).where(User.username == ACTOR_USERNAME))
        assert actor is not None and not actor.active
        pns = session.scalars(select(PN).order_by(PN.pn_norm)).all()
        assert all(pn.catalog_active and pn.created_by == actor.id for pn in pns)
        # 治理标志不影响建品（D-36 第 3 条）；描述按既有快照口径投影。
        assert pns[0].summary == "IMP-A1 的主数据描述"
        assert pns[0].specs == {"容量": "32 GB"}
    state = state_of(postgres_database)
    assert state.cursor == "tail" and state.last_full_pass_completed_at is not None
    assert set(link_map(postgres_database)) == {1, 2, 3}


def test_idempotent_reruns_and_incremental_use_saved_cursor(postgres_database):
    run_full(
        postgres_database,
        ListProvider(
            [envelope([item(1, "IDEM-A"), item(2, "IDEM-B")], has_more=False, next_cursor="tail")]
        ),
    )
    assert count(postgres_database, PN) == 2
    # 追平后增量请求从保存的尾游标开始；空页保留原水位。
    provider = ListProvider([envelope([], has_more=False, next_cursor=None)])
    second = run_full(postgres_database, provider)
    assert second["status"] == "completed" and second["mode"] == "incremental"
    assert second["created_count"] == 0 and second["updated_count"] == 0
    assert provider.requests == [("tail", 200)]
    assert state_of(postgres_database).cursor == "tail"
    # 再来一轮全量：全部走映射更新，不新建。
    third = run_full(
        postgres_database,
        ListProvider([envelope([item(1, "IDEM-A"), item(2, "IDEM-B")], has_more=False)]),
    )
    assert third["created_count"] == 0 and third["updated_count"] == 2
    assert count(postgres_database, PN) == 2


def test_contract_violation_fails_run_without_advancing_watermark(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(1, "CON-A")], has_more=False, next_cursor="tail")]),
    )
    before = state_of(postgres_database).cursor
    bad = ListProvider(
        [{"schemaVersion": 1, "items": [item(2, "CON-B")], "hasMore": False, "nextCursor": ""}]
    )
    result = run_full(postgres_database, bad)
    assert result["status"] == "failed" and "nextCursor" in result["error"]
    assert state_of(postgres_database).cursor == before
    assert count(postgres_database, PN) == 1
    with postgres_database.sessions() as session:
        run = session.scalars(select(CatalogImportRun).order_by(CatalogImportRun.started_at)).all()[
            -1
        ]
        assert run.status == "failed" and run.error


@pytest.mark.parametrize(
    "page",
    [
        # 空页不允许 hasMore=true，nextCursor 必须为 null。
        {"schemaVersion": 1, "items": [], "hasMore": True, "nextCursor": None},
        {"schemaVersion": 1, "items": [], "hasMore": False, "nextCursor": "x"},
        # 非空页必须携带 nextCursor。
        {"schemaVersion": 1, "items": [item(9, "SHAPE-A")], "hasMore": False, "nextCursor": None},
    ],
)
def test_paging_semantics_reject_bad_pages(postgres_database, page):
    result = run_full(postgres_database, ListProvider([page]))
    assert result["status"] == "failed"
    assert count(postgres_database, PN) == 0


def test_tombstone_deactivates_pure_shell_reversibly_without_moving_stock(
    postgres_database,
):
    run_full(
        postgres_database,
        ListProvider([envelope([item(5, "TMB-A")], has_more=False, next_cursor="t1")]),
    )
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "TMB-A"))
        assert pn is not None and pn.catalog_active
    result = run_full(
        postgres_database,
        ListProvider(
            [
                envelope(
                    [item(5, "TMB-A", status="merged", merged_into=9)],
                    has_more=False,
                    next_cursor="t2",
                )
            ]
        ),
    )
    assert result["tombstone_count"] == 1 and result["deactivated_count"] == 1
    # 只镜像墓碑：不搬库存、不建别名合并、数量仍为 0。
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "TMB-A"))
        assert not pn.catalog_active and pn.merged_into_id is None
        assert {sku.grade: sku.qty_on_hand for sku in pn.skus} == {"good": 0, "bad": 0}
    assert count(postgres_database, StockTxn) == 0
    assert conflict_report(postgres_database.sessions) == {}
    assert link_map(postgres_database)[5][1] == "merged"
    # 上游恢复 active（un-merge）：壳恢复上架，身份不变。
    revived = run_full(
        postgres_database,
        ListProvider([envelope([item(5, "TMB-A")], has_more=False, next_cursor="t3")]),
    )
    assert revived["updated_count"] == 1
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "TMB-A"))
        assert pn.catalog_active
    assert link_map(postgres_database)[5][1] == "active"


def test_tombstone_with_history_stays_active_and_records_conflict(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(6, "HIS-A")], has_more=False, next_cursor="h1")]),
    )
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "HIS-A"))
        pn.manual_catalog = {"brand": "人工品牌"}
    run_full(
        postgres_database,
        ListProvider(
            [
                envelope(
                    [item(6, "HIS-A", status="merged", merged_into=7)],
                    has_more=False,
                    next_cursor="h2",
                )
            ]
        ),
    )
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "HIS-A"))
        assert pn.catalog_active  # 有业务引用的商品不下架
        assert pn.manual_catalog == {"brand": "人工品牌"}
    assert conflict_report(postgres_database.sessions) == {"tombstone_existing": 1}
    # 上游恢复 active 且本轮无新冲突：历史 open 冲突自动 resolved。
    run_full(
        postgres_database,
        ListProvider([envelope([item(6, "HIS-A")], has_more=False, next_cursor="h3")]),
    )
    assert conflict_report(postgres_database.sessions) == {}


def test_tombstone_for_part_without_shop_pn_records_mapping_only(postgres_database):
    result = run_full(
        postgres_database,
        ListProvider(
            [envelope([item(8, "GONE-A", status="merged", merged_into=9)], has_more=False)]
        ),
    )
    assert result["tombstone_count"] == 1 and result["created_count"] == 0
    assert count(postgres_database, PN) == 0
    assert link_map(postgres_database)[8] == (None, "merged", 9)
    # 整目录遍历结束 part 9 仍未出现：一跳悬空，收尾转人工而不是静默等待。
    assert conflict_report(postgres_database.sessions) == {"tombstone_not_root": 1}


@pytest.mark.parametrize("bad_target", [None, 0, "9", -1])
def test_merged_row_with_invalid_target_is_invalid_item(postgres_database, bad_target):
    provider = ListProvider(
        [
            envelope(
                [item(4, "BAD-A", status="merged", merged_into=bad_target)],
                has_more=False,
            )
        ]
    )
    result = run_full(postgres_database, provider)
    assert result["skipped_count"] == 1 and result["tombstone_count"] == 0
    assert count(postgres_database, PN) == 0
    assert 4 not in link_map(postgres_database)  # 无效墓碑行不落映射
    assert conflict_report(postgres_database.sessions) == {"invalid_item": 1}


def test_rename_follows_only_pure_shell_and_reports_conflicts(postgres_database, users):
    # 纯壳跟随主数据库改名。
    run_full(
        postgres_database,
        ListProvider([envelope([item(1, "REN-OLD")], has_more=False, next_cursor="r1")]),
    )
    renamed = run_full(
        postgres_database,
        ListProvider([envelope([item(1, "REN-NEW")], has_more=False, next_cursor="r2")]),
    )
    assert renamed["updated_count"] == 1
    assert count(postgres_database, PN) == 1
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "REN-NEW"))
        assert pn is not None and pn.pn_display == "REN-NEW"
        assert pn.itsp_snapshot["pn"] == "REN-NEW"
    # 有历史的壳（人工已确认描述）不跟随改名。
    run_full(
        postgres_database,
        ListProvider([envelope([item(3, "REN-KEEP")], has_more=False, next_cursor="r3")]),
    )
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "REN-KEEP"))
        # 人工修正走 manual_catalog（与真实 PATCH 路径一致），受字段优先级保护。
        pn.manual_catalog = {"summary": "人工已确认描述"}
    run_full(
        postgres_database,
        ListProvider([envelope([item(3, "REN-CHANGED")], has_more=False, next_cursor="r4")]),
    )
    with postgres_database.sessions() as session:
        assert session.scalar(select(PN).where(PN.pn_norm == "REN-CHANGED")) is None
    assert conflict_report(postgres_database.sessions) == {"rename_has_history": 1}
    # 纯壳想改成已有人工 PN 的号码：不抢号，记 rename_occupied。
    with postgres_database.sessions.begin() as session:
        session.add(
            PN(
                pn_norm="REN-TAKEN",
                pn_display="REN-TAKEN",
                created_by=users["staff"].id,
                skus=[SKU(grade="good"), SKU(grade="bad")],
            )
        )
    run_full(
        postgres_database,
        ListProvider([envelope([item(4, "REN-WANT")], has_more=False, next_cursor="r5")]),
    )
    run_full(
        postgres_database,
        ListProvider([envelope([item(4, "REN-TAKEN")], has_more=False, next_cursor="r6")]),
    )
    report = conflict_report(postgres_database.sessions)
    assert report.get("rename_occupied") == 1
    assert (
        count(postgres_database, PN) == 4
    )  # REN-NEW + REN-KEEP + 人工 REN-TAKEN + 未改名的 REN-WANT


def test_shop_already_merged_and_identity_occupied_conflicts(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(1, "MER-A"), item(2, "MER-B")], has_more=False)]),
    )
    with postgres_database.sessions.begin() as session:
        kept = session.scalar(select(PN).where(PN.pn_norm == "MER-A"))
        gone = session.scalar(select(PN).where(PN.pn_norm == "MER-B"))
        gone.merged_into_id = kept.id
        gone.catalog_active = False
    # 上游 active 但商城侧该 PN 已被人工合并：不抢身份，映射让位并记冲突。
    run_full(
        postgres_database,
        ListProvider([envelope([item(2, "MER-B")], has_more=False, next_cursor="m2")]),
    )
    # 两个不同 part 同 pnStd：第二个不能占用第一个的商城 PN。
    run_full(
        postgres_database,
        ListProvider([envelope([item(3, "MER-A")], has_more=False, next_cursor="m3")]),
    )
    assert conflict_report(postgres_database.sessions) == {
        "shop_already_merged": 1,
        "identity_occupied": 1,
    }
    links = link_map(postgres_database)
    assert links[2][0] is None and links[3][0] is None
    assert count(postgres_database, PN) == 2


def test_vcode_candidate_blocks_creation_pending_manual_confirmation(postgres_database, users):
    with postgres_database.sessions.begin() as session:
        session.add(
            PN(
                pn_norm="VCD-1 V1234567890",
                pn_display="VCD-1 V1234567890",
                created_by=users["staff"].id,
                skus=[SKU(grade="good"), SKU(grade="bad")],
            )
        )
    result = run_full(
        postgres_database,
        ListProvider([envelope([item(4, "VCD-1")], has_more=False, next_cursor="v1")]),
    )
    assert result["created_count"] == 0 and result["skipped_count"] == 1
    with postgres_database.sessions() as session:
        assert session.scalar(select(PN).where(PN.pn_norm == "VCD-1")) is None
    assert conflict_report(postgres_database.sessions) == {"vcode_candidate": 1}


@pytest.mark.parametrize(
    "bad_item",
    [
        {"partId": "x", "pnStd": "OK-PN", "status": "active"},
        {"partId": 0, "pnStd": "OK-PN", "status": "active"},
        {"partId": 9, "pnStd": "   ", "status": "active"},
        {"partId": 9, "pnStd": "OK-PN", "status": "pending"},
    ],
)
def test_invalid_items_are_skipped_with_conflict(postgres_database, bad_item):
    provider = ListProvider(
        [envelope([item(1, "OK-ONE"), bad_item], has_more=False, next_cursor="i1")]
    )
    result = run_full(postgres_database, provider)
    assert result["created_count"] == 1 and result["skipped_count"] == 1
    assert conflict_report(postgres_database.sessions) == {"invalid_item": 1}


def test_existing_snapshot_identity_binds_without_creating(postgres_database, users):
    # /snapshots 路径已经写入 exact part_id 的 PN：导入按 part_id 绑定。
    with postgres_database.sessions.begin() as session:
        pn = PN(
            pn_norm="SNAP-BIND",
            pn_display="SNAP-BIND",
            created_by=users["staff"].id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
        session.flush()
        pn.itsp_snapshot = {
            "status": "exact",
            "part_id": 11,
            "pn": "SNAP-BIND",
            "sales_record_count": 9,
            "sales_record_count_as_of": "2026-10-15T18:16:00Z",
            "sales_record_count_part_id": 11,
            "sales_record_count_pn_norm": "SNAP-BIND",
            "fields": {},
            "spec_details": {},
            "checked_at": "2026-10-15T10:00:00Z",
            "attempted_at": "2026-10-15T10:00:00Z",
        }
    result = run_full(
        postgres_database,
        ListProvider([envelope([item(11, "SNAP-BIND")], has_more=False, next_cursor="s1")]),
    )
    assert result["bound_count"] == 1 and result["created_count"] == 0
    assert count(postgres_database, PN) == 1
    with postgres_database.sessions() as session:
        snapshot = session.scalar(select(PN).where(PN.pn_norm == "SNAP-BIND")).itsp_snapshot
        # 导入沿用同身份的可信销售聚合；不覆盖 /snapshots 的调度时间。
        assert snapshot["sales_record_count"] == 9
        assert snapshot["checked_at"] == "2026-10-15T10:00:00Z"
        assert snapshot["list_seen_at"]
        assert "fetch_started_at" not in snapshot


def test_sales_aggregate_cleared_when_identity_changes(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(12, "AGG-A")], has_more=False, next_cursor="a1")]),
    )
    with postgres_database.sessions.begin() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "AGG-A"))
        pn.itsp_snapshot = {
            **pn.itsp_snapshot,
            "sales_record_count": 9,
            "sales_record_count_as_of": "2026-10-15T18:16:00Z",
            "sales_record_count_part_id": 12,
            "sales_record_count_pn_norm": "AGG-A",
        }
    # 纯壳改名后 pn_norm 不再匹配：聚合清空（NULL），不猜零。
    run_full(
        postgres_database,
        ListProvider([envelope([item(12, "AGG-B")], has_more=False, next_cursor="a2")]),
    )
    with postgres_database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.pn_norm == "AGG-B"))
        assert pn.itsp_snapshot["sales_record_count"] is None
        assert pn.itsp_snapshot["sales_record_count_as_of"] is None


def test_full_rescan_due_resets_cursor(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(1, "FULL-A")], has_more=False, next_cursor="f1")]),
    )
    # 构造「已完成但已到期」的状态：started < completed < now-24h。
    with postgres_database.sessions.begin() as session:
        state = session.get(CatalogImportState, "itsp")
        state.full_pass_started_at = now_utc() - timedelta(hours=26)
        state.last_full_pass_completed_at = now_utc() - timedelta(hours=25)
    provider = ListProvider([envelope([item(1, "FULL-A")], has_more=False, next_cursor="f2")])
    result = run_full(postgres_database, provider)
    assert result["mode"] == "full"
    assert provider.requests[0][0] is None  # 从头完整遍历
    with postgres_database.sessions() as session:
        modes = [
            run.mode
            for run in session.scalars(
                select(CatalogImportRun).order_by(CatalogImportRun.started_at)
            ).all()
        ]
    assert modes == ["full", "full"]


def test_tombstone_not_root_reports_conflict(postgres_database):
    # 自指与指向另一个墓碑都只镜像一跳，不猜根。
    run_full(
        postgres_database,
        ListProvider(
            [
                envelope(
                    [
                        item(1, "ROOT-A", status="merged", merged_into=1),
                        item(2, "ROOT-B"),
                        item(3, "ROOT-C", status="merged", merged_into=2),
                    ],
                    has_more=False,
                )
            ]
        ),
    )
    # part 1 自指；part 2 active 建号；part 3 指向墓碑之外的 active part 不算冲突。
    with postgres_database.sessions.begin() as session:
        link = session.get(CatalogPartLink, {"source_namespace": "itsp", "part_id": 2})
        link.status = "merged"  # 人工构造 part 2 也成为墓碑
    run_full(
        postgres_database,
        ListProvider(
            [envelope([item(3, "ROOT-C", status="merged", merged_into=2)], has_more=False)]
        ),
    )
    report = conflict_report(postgres_database.sessions)
    assert report.get("tombstone_not_root") == 2  # 自指 1 + 指向墓碑 2 的 part 3


def test_dry_run_validates_without_writing(postgres_database):
    provider = ListProvider([envelope([item(1, "DRY-A")], has_more=False, next_cursor="d1")])
    result = run_import(
        postgres_database.sessions, import_settings(), provider=provider, dry_run=True
    )
    assert result["items_count"] == 1
    assert count(postgres_database, PN) == 0
    assert count(postgres_database, CatalogImportRun) == 0
    assert state_of(postgres_database) is None


def test_dry_run_advances_local_cursor_across_pages(postgres_database):
    provider = ListProvider(
        [
            envelope([item(1, "DRY-A"), item(2, "DRY-B")], has_more=True, next_cursor="p1"),
            envelope([item(3, "DRY-C")], has_more=False, next_cursor="p2"),
        ]
    )
    result = run_import(
        postgres_database.sessions,
        import_settings(catalog_import_page_size=2),
        provider=provider,
        dry_run=True,
    )
    # 干跑不写库，游标只在本地推进：逐页向前，统计不重复计同一页。
    assert provider.requests == [(None, 2), ("p1", 2)]
    assert result["items_count"] == 3 and result["pages"] == 2
    assert count(postgres_database, PN) == 0
    assert state_of(postgres_database) is None


def test_unconfigured_settings_return_without_network(postgres_database):
    result = run_import(postgres_database.sessions, import_settings(), provider=None)
    assert result["status"] == "unconfigured" and result["pages"] == 0


def test_non_advancing_cursor_fails_run_without_applying(postgres_database):
    run_full(
        postgres_database,
        ListProvider([envelope([item(1, "LOOP-A")], has_more=False, next_cursor="w1")]),
    )
    before = count(postgres_database, PN)
    provider = ListProvider([envelope([item(2, "LOOP-B")], has_more=True, next_cursor="w1")])
    result = run_full(postgres_database, provider)
    # 上游游标不前进等于重放同一页；整轮失败，不应用、不推进水位。
    assert result["status"] == "failed"
    assert "重放" in result["error"]
    assert count(postgres_database, PN) == before
    assert state_of(postgres_database).cursor == "w1"


def test_run_error_hides_unexpected_exception_details(postgres_database):
    class ExplodingProvider:
        def list_parts(self, cursor, limit):
            raise ValueError("boom SECRET-PN-TEXT")

    result = run_full(postgres_database, ExplodingProvider())
    assert result["status"] == "failed"
    # 意外异常只留类别：run 留档与 CLI 输出不得带出可能内嵌 PN 的原始文本。
    assert result["error"] == "ValueError"
    with postgres_database.sessions() as session:
        run = session.scalar(select(CatalogImportRun).order_by(CatalogImportRun.started_at))
        assert run.error == "ValueError" and run.status == "failed"


def test_worker_tick_gates_on_flag_and_interval(postgres_database, monkeypatch):
    import app.worker as worker
    from app.services import catalog_import
    from app.services.cloud_service import CloudPaused

    class PausedCloud:
        def ensure_available(self):
            raise CloudPaused("欠费")

    calls = []
    monkeypatch.setattr(
        catalog_import, "run_import", lambda *args, **kwargs: calls.append(kwargs) or {"pages": 0}
    )
    enabled = import_settings(catalog_import_enabled=True)
    disabled = import_settings(catalog_import_enabled=False)
    worker._last_catalog_import = 0.0
    run_once(postgres_database.sessions, None, PausedCloud(), settings=enabled)
    assert len(calls) == 1 and calls[0]["max_pages"] == enabled.catalog_import_pages_per_tick
    # 间隔内不重复拉取。
    run_once(postgres_database.sessions, None, PausedCloud(), settings=enabled)
    assert len(calls) == 1
    # 开关关闭时不拉取。
    worker._last_catalog_import = 0.0
    run_once(postgres_database.sessions, None, PausedCloud(), settings=disabled)
    assert len(calls) == 1
    worker._last_catalog_import = 0.0


def test_list_parts_enforces_contract_shape_and_size_limits():
    oversized = ItspCatalog(
        "https://example.com/api/integrations/resale/parts",
        "test-token",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, content=b"x" * 4096, headers={"content-encoding": "identity"}
            )
        ),
        list_max_bytes=1024,
    )
    with pytest.raises(CatalogUnavailable):
        oversized.list_parts(None, 10)
    with pytest.raises(ValueError):
        oversized.list_parts(None, 0)
    with pytest.raises(ValueError):
        oversized.list_parts(None, 501)

    def provider_of(payload):
        return ItspCatalog(
            "https://example.com/api/integrations/resale/parts",
            "test-token",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        )

    for payload in (
        {"schemaVersion": 2, "items": [], "hasMore": False, "nextCursor": None},
        {"schemaVersion": 1, "items": {}, "hasMore": False, "nextCursor": None},
        {"schemaVersion": 1, "items": [1], "hasMore": False, "nextCursor": None},
        {"schemaVersion": 1, "items": [], "hasMore": False, "nextCursor": 7},
        {"schemaVersion": 1, "items": [], "hasMore": "no", "nextCursor": None},
        {"schemaVersion": 1, "items": [], "hasMore": False, "nextCursor": "x" * 513},
    ):
        with pytest.raises(CatalogUnavailable):
            provider_of(payload).list_parts(None, 10)

    good = provider_of(
        {"schemaVersion": 1, "items": [item(1, "CLI-A")], "hasMore": False, "nextCursor": "c1"}
    )
    assert good.list_parts("cursor", 10)["nextCursor"] == "c1"
