"""3 万级目录导入规模验证：耗时、幂等与有界查询（scale 标记，可 -m "not scale" 跳过）。

同时给出本轮两项优化的规模数字：无变化全量重扫只推进 link.last_seen_at（unchanged），
以及纯目录壳不进 NocoDB 投影、dirty 页尾即清（改动前 3 万建号约堆 3×ACTIVE 条积压）。
"""

import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_nocodb_bridge import setup as projection_setup

from app.catalog_import_models import CatalogPartLink
from app.catalog_task_models import CatalogTask
from app.config import Settings
from app.models import PN, SKU, AgentJob, StockTxn, now_utc
from app.nocodb_bridge_models import NocoProjectionDirty
from app.services.catalog_import import run_import
from app.services.itsp_catalog import sync_catalog
from app.services.nocodb_bridge import refresh_projection

pytestmark = [pytest.mark.postgres, pytest.mark.scale]

ACTIVE = 30000
TOMBSTONES = 113
TOTAL = ACTIVE + TOMBSTONES


def small_item(part, pn):
    return {
        "partId": part,
        "pnStd": pn,
        "status": "active",
        "mergedIntoId": None,
        "mergedIntoPnStd": None,
        "machineOrPart": None,
        "description": f"规模商品 {pn}",
        "brand": None,
        "categoryMajor": None,
        "categoryMinor": None,
        "unit": None,
        "needsReview": part % 7 == 0,
        "isExcluded": part % 11 == 0,
        "lockedFields": [],
        "updatedAt": "2026-10-16T00:00:00Z",
        "specs": [],
    }


def make_items():
    items = [small_item(part, f"SCALE-{part:05d}") for part in range(1, ACTIVE + 1)]
    for index in range(TOMBSTONES):
        part = ACTIVE + 1 + index
        items.append(
            {
                **small_item(part, f"SCALE-MERGED-{index:03d}"),
                "status": "merged",
                "mergedIntoId": 1 + index * 266,
            }
        )
    return items


class BigProvider:
    """游标用整数串分页；非空页恒带 nextCursor，越过末尾返回空页。"""

    def __init__(self, items):
        self.items, self.requests = items, []
        self._next = None

    def list_parts(self, cursor, limit):
        # 游标按调用方水位记录，但定位用自身推进：模拟真实上游对任意水位
        # 都只回传该水位之后（updatedAt 更新）的行，而不是按列表位置寻址。
        self.requests.append(cursor)
        start = int(self._next) if self._next else 0
        page = self.items[start : start + limit]
        self._next = str(start + limit) if page else None
        return {
            "schemaVersion": 1,
            "items": page,
            "hasMore": start + limit < len(self.items),
            "nextCursor": str(start + limit) if page else None,
        }


def test_import_30k_catalog_end_to_end(login_client, postgres_database, users):
    def counted(*entities):
        with postgres_database.sessions() as session:
            return session.scalar(select(func.count()).select_from(*entities))

    # 先有既有业务数据（台账入库 + NocoDB 投影 bootstrap），再导入整目录。
    projection_schema = f"scale_projection_{uuid4().hex[:8]}"
    projection = (postgres_database.engine, projection_schema)
    *_, stock_table = projection_setup(
        login_client(), postgres_database, projection, users["admin"].id
    )

    def stock_rows():
        with projection[0].connect() as connection:
            return connection.scalar(select(func.count()).select_from(stock_table))

    baseline = {
        "pn": counted(PN),
        "sku": counted(SKU),
        "txn": counted(StockTxn),
        "jobs": counted(AgentJob),
        "tasks": counted(CatalogTask),
        "stock_rows": stock_rows(),
    }
    assert baseline["pn"] > 0 and baseline["txn"] > 0  # 库里确有既有数据
    assert baseline["stock_rows"] > 0  # 既有台账 PN 已进库存投影

    items = make_items()
    settings = Settings(app_env="test", catalog_import_page_size=200)

    started = time.monotonic()
    result = run_import(postgres_database.sessions, settings, provider=BigProvider(items))
    full_seconds = time.monotonic() - started
    assert result["status"] == "completed", result
    assert result["created_count"] == ACTIVE, result
    assert result["tombstone_count"] == TOMBSTONES, result
    assert result["deactivated_count"] == 0  # 无商城 PN 的墓碑只记映射
    assert result["conflict_count"] == 0, result
    # ≥200 行/秒是本地规模证据（PM 基线约 51→实测 219–241），CI 共享机抖动大，此处不断言速率。
    print(
        f"\n[ scale ] 全量导入 {TOTAL} 行 = {result['pages']} 页，"
        f"{full_seconds:.1f}s（{TOTAL / full_seconds:.0f} 行/秒，"
        f"均 {full_seconds / result['pages']:.2f}s/页），elapsed={result['elapsed_seconds']}s"
        f"；≥200 行/秒仅本地证据，CI 不断言"
    )

    # 建号零库存：不写数量流水，不排研究任务；既有行原样保留。
    assert counted(PN) == baseline["pn"] + ACTIVE
    assert counted(SKU) == baseline["sku"] + ACTIVE * 2
    assert counted(StockTxn) == baseline["txn"]
    assert counted(AgentJob) == baseline["jobs"]
    assert counted(CatalogTask) == baseline["tasks"]
    # 壳 PN 的 dirty 在每页事务内删除，不留在队列里（改动前此处约 3×ACTIVE 条）。
    assert counted(NocoProjectionDirty) < 1000

    # 无变化增量：空页保持水位，幂等耗时可接受。
    started = time.monotonic()
    quiet = run_import(postgres_database.sessions, settings, provider=BigProvider([]))
    print(f"[ scale ] 无变化增量 {time.monotonic() - started:.2f}s")
    assert quiet["created_count"] == 0 and quiet["updated_count"] == 0

    # 增量：只送 150 行变更，更新不重复建号。
    changed = [
        {**items[index], "description": "改后的描述", "updatedAt": "2026-10-16T01:00:00Z"}
        for index in range(0, ACTIVE, ACTIVE // 150)
    ]
    started = time.monotonic()
    incremental = run_import(postgres_database.sessions, settings, provider=BigProvider(changed))
    assert incremental["mode"] == "incremental", incremental
    assert incremental["created_count"] == 0 and incremental["updated_count"] == len(changed)
    print(f"[ scale ] 增量 {len(changed)} 行 {time.monotonic() - started:.2f}s")
    with postgres_database.sessions() as session:
        updated_parts = {
            part_id: (pn.id, pn.itsp_snapshot)
            for part_id, pn in session.execute(
                select(CatalogPartLink.part_id, PN)
                .join(PN, PN.id == CatalogPartLink.pn_id)
                .where(
                    CatalogPartLink.source_namespace == "itsp",
                    CatalogPartLink.part_id.in_([1, 201]),
                )
            )
        }
    assert set(updated_parts) == {1, 201}
    updated_snapshots = {str(pn_id): snapshot for pn_id, snapshot in updated_parts.values()}

    # 员工分页列表与资料待办在有界页大小下保持可响应。
    client = login_client()
    for path in ("/api/pn?page_size=20", "/api/catalog-tasks?status=all&page_size=20"):
        started = time.monotonic()
        response = client.get(path)
        assert response.status_code == 200, (path, response.text[:200])
        assert len(response.json()["items"]) <= 20
        print(f"[ scale ] {path.split('?')[0]} 首页 {time.monotonic() - started:.2f}s")

    # 只读同步到期筛选在 3 万行上有界：单轮最多取 100 个候选。
    state = {"fetched": 0}

    def fetch(batch):
        state["fetched"] += len(batch)
        stamp = now_utc().isoformat()
        missing = {
            "status": "not_found",
            "fields": {},
            "sales_record_count": None,
            "sales_record_count_as_of": None,
        }
        # 本节只测有界候选；保留重扫断言目标的真实当前资料，避免随机
        # 选中该 PN 时被此处的 not_found 合成响应提前替换快照。
        return {
            key: {
                **updated_snapshots.get(key, missing),
                "checked_at": stamp,
                "attempted_at": stamp,
            }
            for key in batch
        }

    started = time.monotonic()
    sync_result = sync_catalog(
        postgres_database.sessions,
        Settings(),
        provider=type("P", (), {"fetch": staticmethod(fetch)})(),
    )
    print(f"[ scale ] 只读同步到期筛选 {time.monotonic() - started:.2f}s")
    assert 0 < sync_result["checked"] <= 100
    assert state["fetched"] == sync_result["checked"]

    # NocoDB 投影（目录导入配套门槛）：纯目录壳不进库存投影，导入建号的 dirty
    # 在页尾同事务删除——不再出现 3 万级积压（改动前约 3×ACTIVE 条、
    # 单轮 1000 条要连跑约 90 轮、每轮 17.5s）。这里只应剩既有台账的少量 dirty。
    leftover = counted(NocoProjectionDirty)
    assert leftover < 1000, leftover
    started = time.monotonic()
    worked = refresh_projection(
        postgres_database.sessions,
        postgres_database.engine,
        schema=projection_schema,
        batch_size=500,
    )
    remaining = counted(NocoProjectionDirty)
    elapsed = time.monotonic() - started
    print(f"[ scale ] 投影单轮消费 {worked}（dirty 剩余 {remaining}）{elapsed:.2f}s")
    assert worked <= 1000
    assert stock_rows() == baseline["stock_rows"]  # 3 万壳没有挤进投影表

    # 全量对账幂等：重置游标重跑前两页，不再新建；无变化行只推进 last_seen_at。
    # 此处刻意重送读取于增量前的旧页：parts 1/201 的 00:00 版本不能覆盖
    # 已应用的 01:00 资料；它们与其余 398 行都记 unchanged，不能倒写旧描述。
    from datetime import timedelta

    from sqlalchemy import text

    from app.catalog_import_models import CatalogImportState

    with postgres_database.sessions.begin() as session:
        row = session.get(CatalogImportState, "itsp")
        row.full_pass_started_at = now_utc() - timedelta(hours=26)
        row.last_full_pass_completed_at = now_utc() - timedelta(hours=25)
    started = time.monotonic()
    rescan = run_import(
        postgres_database.sessions, settings, provider=BigProvider(items), max_pages=2
    )
    rescan_seconds = time.monotonic() - started
    assert rescan["mode"] == "full" and rescan["created_count"] == 0
    assert rescan["updated_count"] == 0 and rescan["unchanged_count"] == 400, rescan
    assert counted(PN) == baseline["pn"] + ACTIVE
    assert counted(SKU) == baseline["sku"] + ACTIVE * 2
    assert counted(StockTxn) == baseline["txn"]
    with postgres_database.sessions() as session:
        for part_id, (pn_id, snapshot) in updated_parts.items():
            link = session.get(CatalogPartLink, ("itsp", part_id))
            pn = session.get(PN, pn_id)
            assert link.pn_id == pn_id and pn.pn_display == f"SCALE-{part_id:05d}"
            assert link.upstream_updated_at.isoformat() == "2026-10-16T01:00:00+00:00"
            assert pn.itsp_snapshot["part_id"] == part_id
            assert pn.itsp_snapshot["upstream_updated_at"] == snapshot["upstream_updated_at"]
            assert pn.itsp_snapshot["fields"]["summary"] == "改后的描述"
            assert pn.summary == "改后的描述"
    print(
        f"[ scale ] 全量重扫前两页未新建，unchanged={rescan['unchanged_count']} "
        f"{rescan_seconds:.2f}s（{400 / rescan_seconds:.0f} 行/秒）"
    )

    with postgres_database.engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{projection_schema}" CASCADE'))
