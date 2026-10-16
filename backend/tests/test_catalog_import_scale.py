"""3 万级目录导入规模验证：耗时、幂等与有界查询（scale 标记，可 -m "not scale" 跳过）。"""

import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from test_nocodb_bridge import setup as projection_setup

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
    projection_setup(login_client(), postgres_database, projection, users["admin"].id)
    baseline = {
        "pn": counted(PN),
        "sku": counted(SKU),
        "txn": counted(StockTxn),
        "jobs": counted(AgentJob),
        "tasks": counted(CatalogTask),
    }
    assert baseline["pn"] > 0 and baseline["txn"] > 0  # 库里确有既有数据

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
    print(
        f"\n[ scale ] 全量导入 {TOTAL} 行 = {result['pages']} 页，"
        f"{full_seconds:.1f}s（{TOTAL / full_seconds:.0f} 行/秒，"
        f"均 {full_seconds / result['pages']:.2f}s/页），elapsed={result['elapsed_seconds']}s"
    )

    # 建号零库存：不写数量流水，不排研究任务；既有行原样保留。
    assert counted(PN) == baseline["pn"] + ACTIVE
    assert counted(SKU) == baseline["sku"] + ACTIVE * 2
    assert counted(StockTxn) == baseline["txn"]
    assert counted(AgentJob) == baseline["jobs"]
    assert counted(CatalogTask) == baseline["tasks"]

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
        return {
            key: {
                "status": "not_found",
                "fields": {},
                "sales_record_count": None,
                "sales_record_count_as_of": None,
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

    # NocoDB 投影：3 万级 dirty 积压下单轮消费仍有界（≤ batch + 压缩各 500）。
    assert counted(NocoProjectionDirty) > ACTIVE  # 导入写入都进入了 dirty 队列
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
    assert 0 < worked <= 1000
    assert remaining > ACTIVE - 1000

    # 全量对账幂等：重置游标重跑前两页，不再新建。
    from datetime import timedelta

    from sqlalchemy import text

    from app.catalog_import_models import CatalogImportState

    with postgres_database.sessions.begin() as session:
        row = session.get(CatalogImportState, "itsp")
        row.full_pass_started_at = now_utc() - timedelta(hours=26)
        row.last_full_pass_completed_at = now_utc() - timedelta(hours=25)
    rescan = run_import(
        postgres_database.sessions, settings, provider=BigProvider(items), max_pages=2
    )
    assert rescan["mode"] == "full" and rescan["created_count"] == 0
    assert counted(PN) == baseline["pn"] + ACTIVE
    print("[ scale ] 全量重扫前两页未新建任何商品")

    with postgres_database.engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{projection_schema}" CASCADE'))
