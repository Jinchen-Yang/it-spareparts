"""资料来源、解析与白名单：真实数据留在生产，测试只使用合成商品。"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from research_test_helpers import enqueue_manual
from sqlalchemy import select

from app.agents.jobs import apply_fields, claim_research
from app.config import Settings
from app.models import PN, AgentJob, now_utc
from app.services.catalog import (
    _excel_values,
    record_manual_catalog_fields,
    refresh_catalog,
    research_context,
)
from app.services.description_parser import parse_description
from app.services.itsp_catalog import CatalogUnavailable, ItspCatalog, sync_catalog


def test_parser_keeps_part_suffix_and_separates_manufacturer():
    parsed = parse_description("H3C-内存-16GB-DDR4-2666P-R-2Rx4-SK hynix")
    assert parsed["fields"]["brand"] == "H3C"
    assert parsed["fields"]["manufacturer"] == "SK hynix"
    assert parsed["fields"]["specs"] == {
        "容量": "16 GB",
        "内存代际": "DDR4",
        "速度等级": "2666P",
        "Rank": "2RX4",
    }
    assert "DDR4-2666P-R" in parsed["fields"]["summary"]
    assert parsed["unparsed"] == [parsed["fields"]["summary"]]


def test_disk_units_do_not_turn_interface_speed_into_capacity():
    parsed = parse_description("硬盘-600GB-SAS-12Gb/s-10K-2.5寸-希捷")
    assert parsed["fields"]["specs"] == {
        "容量": "600 GB",
        "接口": "SAS",
        "速率": "12 Gbps",
        "转速": "10000 rpm",
        "尺寸": "2.5 英寸",
    }
    assert parsed["fields"]["manufacturer"] == "Seagate"


def test_conflicting_excel_parameters_not_last_row_wins():
    def row(number, desc):
        return SimpleNamespace(
            description=desc,
            batch_id=uuid4(),
            row_number=number,
            source_sheet="备件明细",
            ordered_pn="ORDER-A",
            received_pn="REAL-B",
        )

    a = row(2, "H3C 内存 8GB DDR4")
    b = row(3, "H3C 内存 16GB DDR4")
    values, conflicts, descriptions = _excel_values([a, b])
    reverse, _, _ = _excel_values([b, a])
    assert values == reverse
    assert "specs.容量" not in values
    assert len(conflicts["specs.容量"]) == 2
    assert values["brand"] == "H3C"
    assert len(descriptions) == 2


def create_pn(database, users, **values):
    with database.sessions.begin() as session:
        pn = PN(pn_norm="REAL-B", pn_display="REAL-B", created_by=users["admin"].id, **values)
        session.add(pn)
        session.flush()
        return pn.id


def test_manual_clear_and_specs_are_protected_per_key(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        pn.itsp_snapshot = {
            "status": "exact",
            "part_id": 1,
            "fields": {
                "brand": "H3C",
                "summary": "主数据描述",
                "specs": {"容量": "16 GB", "频率": "2666 MHz"},
            },
        }
        refresh_catalog(session, pn)
        assert pn.specs["容量"] == "16 GB"
        record_manual_catalog_fields(pn, {"brand": "", "specs": {"容量": None}})
        refresh_catalog(session, pn)
        assert pn.brand == "" and "容量" not in pn.specs
        assert pn.specs["频率"] == "2666 MHz"
        assert pn.field_sources["brand"]["source"] == "manual"
        assert pn.field_sources["specs.容量"]["value"] is None
        refresh_catalog(session, pn)
        assert pn.brand == "" and "容量" not in pn.specs


def test_legacy_nonempty_values_remain_across_refreshes(postgres_database, users):
    identifier = create_pn(postgres_database, users, brand="旧品牌")
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        refresh_catalog(session, pn)
        refresh_catalog(session, pn)
        assert pn.brand == "旧品牌"


def test_resolve_requires_full_exact_and_active_snapshot():
    requests = []

    def reply(request):
        import json

        requests.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/resolve"):
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "items": [
                        {"sourceKey": "a", "status": "exact", "partId": 1, "pnStd": "REAL-B"},
                        {"sourceKey": "b", "status": "exact", "partId": 2, "pnStd": "REAL"},
                        {"sourceKey": "c", "status": "alias", "partId": 1, "pnStd": "REAL-B"},
                        {"sourceKey": "d", "status": "exact", "partId": 3, "pnStd": "OLD-C"},
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "schemaVersion": 1,
                "items": [
                    {
                        "requestedPartId": 1,
                        "partId": 1,
                        "pnStd": "REAL-B",
                        "status": "active",
                        "needsReview": True,
                        "brand": "H3C",
                        "description": "DDR4 内存 Samsung",
                        "specs": [{"key": "容量", "value": "16", "unit": "GB", "source": "manual"}],
                    },
                    {"requestedPartId": 3, "partId": 3, "pnStd": "OLD-C", "status": "inactive"},
                ],
            },
        )

    provider = ItspCatalog(
        "https://example.com/api/integrations/resale/parts",
        "test-token",
        transport=httpx.MockTransport(reply),
    )
    result = provider.fetch({"a": "real-b", "b": "REAL-FW", "c": "OTHER", "d": "OLD-C"})
    assert result["a"]["status"] == "exact"
    assert result["a"]["needs_review"] is True
    assert result["a"]["fields"]["specs"] == {"容量": "16 GB"}
    assert result["a"]["fields"]["manufacturer"] == "Samsung"
    assert result["a"]["spec_details"]["容量"]["unit"] == "GB"
    assert result["b"]["status"] == "mismatch"
    assert result["c"]["status"] == "alias"
    assert result["d"]["status"] == "inactive"
    assert requests[1][1] == {"partIds": [1, 3]}


def test_upstream_failure_retains_latest_good_snapshot_and_manual_edit(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        pn.itsp_snapshot = {
            "status": "exact",
            "checked_at": (now_utc() - timedelta(days=2)).isoformat(),
            "fields": {"brand": "H3C"},
        }
        refresh_catalog(session, pn)

    class Fails:
        def fetch(self, items):
            raise CatalogUnavailable("上游商品只读查询暂不可用")

    status = sync_catalog(postgres_database.sessions, Settings(), provider=Fails())
    assert status["status"] == "unavailable"
    with postgres_database.sessions() as session:
        pn = session.get(PN, identifier)
        assert pn.brand == "H3C" and pn.itsp_snapshot["status"] == "exact"
    assert sync_catalog(postgres_database.sessions, Settings(), provider=Fails())["checked"] == 0


def test_cancelled_job_does_not_block_requeue_and_inactive_is_not_claimed(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        old, _ = enqueue_manual(session, pn)
        old.status = "cancelled"
        new, created = enqueue_manual(session, pn)
        assert created and new.id != old.id
        pn.catalog_active = False
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7) is None
        session.get(PN, identifier).catalog_active = True
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.7, pn_ids=[uuid4()]) is None
        assert claim_research(session, 0.7, pn_ids=[identifier]) is not None


def test_ai_rechecks_current_upstream_and_only_fills_missing_spec_keys(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        enqueue_manual(session, session.get(PN, identifier))
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        pn.itsp_snapshot = {
            "status": "exact",
            "fields": {"brand": "上游品牌", "specs": {"容量": "16 GB"}},
        }
        record_manual_catalog_fields(pn, {"manufacturer": ""})
    with postgres_database.sessions.begin() as session:
        apply_fields(
            session,
            claim,
            {
                "fields": [
                    {"field": "brand", "value": "AI品牌", "confidence": 0.9, "eligible": True},
                    {
                        "field": "manufacturer",
                        "value": "AI厂商",
                        "confidence": 0.9,
                        "eligible": True,
                    },
                    {
                        "field": "specs",
                        "value": {"容量": "32 GB", "代际": "DDR4"},
                        "confidence": 0.9,
                        "eligible": True,
                    },
                ]
            },
        )
    with postgres_database.sessions() as session:
        pn = session.get(PN, identifier)
        assert pn.brand == "上游品牌" and pn.manufacturer == ""
        assert pn.specs == {"容量": "16 GB", "代际": "DDR4"}
        assert pn.field_sources["specs.代际"]["source"] == "ai"
        assert session.scalar(select(AgentJob)).status == "done"
        context = research_context(pn)
        assert set(context) == {
            "received_pn",
            "ordered_pns",
            "fields",
            "sku_fields",
            "missing_fields",
            "conflicted_fields",
        }


def add_applied_rows(session, pn, user, descriptions):
    from app.models import SKU, ImportBatch, ImportRow

    batch = ImportBatch(
        file_name="synthetic.xlsx",
        file_sha256=uuid4().hex * 2,
        adapter_version="project-ledger-v3",
        rows=len(descriptions),
        summary=[],
        status="applied",
        created_by=user.id,
    )
    sku = SKU(pn_id=pn.id, grade="good")
    session.add_all([batch, sku])
    session.flush()
    for number, description in enumerate(descriptions, 2):
        session.add(
            ImportRow(
                batch_id=batch.id,
                row_number=number,
                sku_id=sku.id,
                pn_norm=pn.pn_norm,
                ordered_pn=f" order-{number} ",
                received_pn=pn.pn_display,
                grade="good",
                description=description,
                origin={"inspector": "PRIVATE-INSPECTOR", "contract": "PRIVATE-CONTRACT"},
            )
        )
    session.flush()
    return batch


def test_excel_upstream_manual_priority_and_revert_removes_only_excel(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        batch = add_applied_rows(session, pn, users["admin"], ["H3C 内存 16GB DDR4 Samsung"])
        refresh_catalog(session, pn)
        assert pn.ordered_pns == ["ORDER-2"]
        assert pn.brand == "H3C"
        assert pn.specs["容量"] == "16 GB"
        assert "PRIVATE" not in pn.search_text
        assert "PRIVATE" not in str(research_context(pn))
        pn.itsp_snapshot = {
            "status": "exact",
            "fields": {"brand": "上游品牌", "specs": {"容量": "32 GB"}},
        }
        refresh_catalog(session, pn)
        assert pn.specs == {"容量": "32 GB", "内存代际": "DDR4"}
        assert pn.excel_descriptions[0]["description"] == "H3C 内存 16GB DDR4 Samsung"
        record_manual_catalog_fields(pn, {"summary": "人工描述"})
        refresh_catalog(session, pn)
        batch.status = "reverted"
        refresh_catalog(session, pn)
        assert pn.summary == "人工描述" and pn.brand == "上游品牌"
        assert pn.specs == {"容量": "32 GB"}
        assert pn.ordered_pns == [] and pn.excel_descriptions == []


def test_ai_cannot_decide_conflicting_excel_parameter(postgres_database, users):
    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        add_applied_rows(session, pn, users["admin"], ["H3C 内存 8GB DDR4", "H3C 内存 16GB DDR4"])
        refresh_catalog(session, pn)
        enqueue_manual(session, pn)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
        apply_fields(
            session,
            claim,
            {
                "fields": [
                    {
                        "field": "specs",
                        "value": {"容量": "8 GB", "频率": "2666 MHz"},
                        "confidence": 0.99,
                        "eligible": True,
                    }
                ]
            },
        )
        pn = session.get(PN, identifier)
        assert "容量" not in pn.specs
        assert pn.specs["频率"] == "2666 MHz"
        assert pn.fill_status == "needs_review"


def test_24h_snapshot_refresh_and_manual_edit_during_fetch(postgres_database, users):
    identifier = create_pn(postgres_database, users)

    class Provider:
        calls = 0

        def fetch(self, items):
            self.calls += 1
            with postgres_database.sessions.begin() as session:
                pn = session.get(PN, identifier)
                record_manual_catalog_fields(pn, {"brand": "人工并发编辑"})
            return {
                str(identifier): {
                    "status": "exact",
                    "checked_at": now_utc().isoformat(),
                    "fields": {"brand": "上游品牌", "summary": "上游描述"},
                }
            }

    provider = Provider()
    result = sync_catalog(postgres_database.sessions, Settings(), provider=provider)
    assert result["exact"] == 1
    with postgres_database.sessions() as session:
        pn = session.get(PN, identifier)
        assert pn.brand == "人工并发编辑" and pn.summary == "上游描述"
    assert sync_catalog(postgres_database.sessions, Settings(), provider=provider)["checked"] == 0
    assert provider.calls == 1


def test_due_selection_runs_in_sql_and_limit_keeps_only_due_rows(postgres_database, users):
    now = now_utc()
    stamps = {
        "SQL-FRESH": (now - timedelta(hours=1)).isoformat(),
        "SQL-DUE": (now - timedelta(days=3)).isoformat(),
        "SQL-BROKEN": "not-a-timestamp",
        "SQL-EMPTY": None,
    }
    with postgres_database.sessions.begin() as session:
        for index, (name, stamp) in enumerate(stamps.items()):
            session.add(
                PN(
                    pn_norm=name,
                    pn_display=name,
                    created_by=users["admin"].id,
                    created_at=now - timedelta(minutes=10 - index),
                    itsp_snapshot={"attempted_at": stamp} if stamp else None,
                )
            )
    fetched = []

    class Provider:
        def fetch(self, items):
            fetched.extend(sorted(items.values()))
            stamp = now.isoformat()
            return {
                key: {
                    "status": "not_found",
                    "fields": {},
                    "sales_record_count": None,
                    "sales_record_count_as_of": None,
                    "checked_at": stamp,
                    "attempted_at": stamp,
                }
                for key in items
            }

    result = sync_catalog(postgres_database.sessions, Settings(), provider=Provider(), limit=2)
    # 到期（含时间不可解析与空快照）才进候选批；上限在 SQL 侧截断。
    assert result["checked"] == 2
    assert fetched == ["SQL-BROKEN", "SQL-DUE"]

def test_upstream_spec_keys_map_to_same_keys_as_excel():
    from app.services.itsp_catalog import map_snapshot

    mapped = map_snapshot(
        {
            "partId": 1,
            "pnStd": "B",
            "description": "H3C 内存 DDR4",
            "specs": [
                {"key": "capacity", "value": "16", "unit": "GB", "source": "manual"},
                {"key": "generation", "value": "DDR4", "unit": "", "source": "excel"},
                {"key": "speed", "value": "2666P", "unit": "", "source": "excel"},
            ],
        }
    )
    assert mapped["fields"]["specs"] == {"容量": "16 GB", "内存代际": "DDR4", "速度等级": "2666P"}
    assert mapped["spec_details"]["容量"]["raw_key"] == "capacity"


@pytest.mark.parametrize(
    "raw_key,canonical,value,unit",
    [
        ("cores", "核数", 24, "cores"),
        ("cpu_cores", "核数", 24, "cores"),
        ("cpuCores", "核数", 24, "cores"),
        ("core_count", "核数", 24, "cores"),
        ("number_of_cores", "核数", 24, "cores"),
        ("核心数", "核数", 24, "核"),
        ("threads", "线程数", 48, "threads"),
        ("thread_count", "线程数", 48, "threads"),
        ("number_of_threads", "线程数", 48, "threads"),
        ("socket", "插槽", "SP3", ""),
        ("cpu_socket", "插槽", "SP3", ""),
        ("socket_type", "插槽", "SP3", ""),
        ("base_frequency", "主频", "2.4", "GHz"),
        ("base_clock", "主频", "2.4", "GHz"),
        ("BASE CLOCK", "主频", "2.4", "GHz"),
        ("turbo_frequency", "睿频", "3.4", "GHz"),
        ("boost_clock", "睿频", "3.4", "GHz"),
        ("boostClock", "睿频", "3.4", "GHz"),
        ("cache_size", "缓存", 128, "MB"),
        ("l3_cache", "三级缓存", 128, "MB"),
        ("l2_cache", "l2_cache", 12, "MB"),
        ("unknown-CPU-field", "unknown-CPU-field", "original", ""),
    ],
)
def test_cpu_spec_aliases_preserve_original_values_and_units(raw_key, canonical, value, unit):
    from app.services.itsp_catalog import map_snapshot

    mapped = map_snapshot(
        {
            "partId": 1,
            "pnStd": "CPU-SYNTHETIC",
            "specs": [{"key": raw_key, "value": value, "unit": unit, "source": "manual"}],
        }
    )
    assert mapped["fields"]["specs"] == {canonical: f"{value} {unit}".strip()}
    assert mapped["spec_details"][canonical] == {
        "raw_key": raw_key,
        "raw_value": str(value),
        "unit": unit,
        "upstream_source": "manual",
    }


def test_cpu_cache_layer_is_not_collapsed_into_unspecified_cache():
    from app.services.itsp_catalog import map_snapshot

    mapped = map_snapshot(
        {
            "partId": 1,
            "pnStd": "CPU-SYNTHETIC",
            "specs": [
                {"key": "cache_size", "value": 140, "unit": "MB", "source": "manual"},
                {"key": "l3_cache", "value": 128, "unit": "MB", "source": "datasheet"},
            ],
        }
    )
    assert mapped["fields"]["specs"] == {"缓存": "140 MB", "三级缓存": "128 MB"}
    assert mapped["spec_details"]["缓存"]["raw_key"] == "cache_size"
    assert mapped["spec_details"]["三级缓存"]["raw_key"] == "l3_cache"
    assert mapped["spec_details"]["三级缓存"]["upstream_source"] == "datasheet"


def test_upstream_cpu_core_count_overrides_excel_without_duplicate_alias(postgres_database, users):
    from app.services.itsp_catalog import map_snapshot

    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        add_applied_rows(session, pn, users["admin"], ["处理器 32 Cores 64 Threads"])
        refresh_catalog(session, pn)
        assert pn.specs["核数"] == 32
        pn.itsp_snapshot = map_snapshot(
            {
                "partId": 100,
                "pnStd": pn.pn_display,
                "specs": [{"key": "cores", "value": 24, "unit": "cores", "source": "manual"}],
            }
        )
        refresh_catalog(session, pn)
    with postgres_database.sessions() as session:
        pn = session.get(PN, identifier)
        assert pn.specs == {"核数": "24 cores", "线程数": 64}
        assert pn.field_sources["specs.核数"] == {
            "source": "itsp",
            "value": "24 cores",
            "part_id": 100,
            "checked_at": None,
            "raw_key": "cores",
            "raw_value": "24",
            "unit": "cores",
            "upstream_source": "manual",
        }
        assert pn.field_sources["specs.线程数"]["source"] == "excel"
        assert pn.excel_descriptions[0]["parsed"]["fields"]["specs"]["核数"] == 32


def test_ai_does_not_publish_copy_derived_from_outdated_catalog(postgres_database, users):
    from app.models import SKU

    identifier = create_pn(postgres_database, users)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        pn.skus = [SKU(grade="good"), SKU(grade="bad")]
        pn.itsp_snapshot = {"status": "exact", "fields": {"specs": {"容量": "8 GB"}}}
        refresh_catalog(session, pn)
        enqueue_manual(session, pn)
    with postgres_database.sessions.begin() as session:
        claim = claim_research(session, 0.7)
    with postgres_database.sessions.begin() as session:
        pn = session.get(PN, identifier)
        pn.itsp_snapshot = {"status": "exact", "fields": {"specs": {"容量": "16 GB"}}}
    with postgres_database.sessions.begin() as session:
        apply_fields(
            session,
            claim,
            {
                "fields": [
                    {
                        "field": "good_title",
                        "value": "8GB 内存",
                        "confidence": 0.99,
                        "eligible": True,
                    }
                ]
            },
        )
        pn = session.get(PN, identifier)
        assert pn.specs["容量"] == "16 GB"
        assert next(sku for sku in pn.skus if sku.grade == "good").title == ""


def test_old_sync_response_cannot_overwrite_a_newer_snapshot(postgres_database, users):
    identifier = create_pn(postgres_database, users)

    class SlowReply:
        def fetch(self, items):
            with postgres_database.sessions.begin() as session:
                pn = session.get(PN, identifier)
                pn.itsp_snapshot = {
                    "status": "exact",
                    "fetch_started_at": (now_utc() + timedelta(seconds=1)).isoformat(),
                    "fields": {"brand": "新一轮结果"},
                }
                refresh_catalog(session, pn)
            return {
                str(identifier): {
                    "status": "exact",
                    "checked_at": now_utc().isoformat(),
                    "fields": {"brand": "旧请求结果"},
                }
            }

    sync_catalog(postgres_database.sessions, Settings(), provider=SlowReply())
    with postgres_database.sessions() as session:
        assert session.get(PN, identifier).brand == "新一轮结果"


def test_size_is_not_extracted_from_firmware_number():
    parsed = parse_description("硬盘 固件1.2.5 600GB SAS")
    assert "尺寸" not in parsed["fields"]["specs"]


def test_switch_without_power_supply_is_not_classified_as_power():
    parsed = parse_description(
        "装配组件-DEMO-SW-L3以太网交换机主机(48*SFP28+8*QSFP28)-(无电源无风扇)-国内版"
    )
    assert parsed["fields"]["category_major"] == "网络设备"
    assert parsed["fields"]["category_minor"] == "交换机"


def test_network_card_with_sfp_interface_is_not_an_optical_transceiver():
    parsed = parse_description("网卡-16Gb/s-SFP+-2端口-PCIe3.0 x8-HHHL-服务器物料")
    assert parsed["fields"]["category_major"] == "网络设备"
    assert parsed["fields"]["category_minor"] == "网卡"


def test_storage_expander_supporting_ssds_is_not_an_ssd():
    parsed = parse_description(
        "H3C,DEMO-NVME,4 Ports NVMe SSD Expander Module(Supporting 4 NVMe SSDs),Domestic Version"
    )
    assert parsed["fields"]["category_major"] == "卡"
    assert parsed["fields"]["category_minor"] == "存储扩展卡"


def test_explicit_backplane_and_cpu_board_win_over_supported_parts():
    assert (
        parse_description("HP Disk Backplane SAS/SATA 8-Slot")["fields"]["category_minor"] == "背板"
    )
    assert (
        parse_description("HP CPU Board 2nd Processor and Memory Board")["fields"]["category_minor"]
        == "系统主板"
    )


def test_pcie_switch_board_is_an_expansion_board_not_network_switch():
    parsed = parse_description("DEMO GPU Rack Server PCIE Switch Board, Monolithic")
    assert parsed["fields"]["category_major"] == "卡"
    assert parsed["fields"]["category_minor"] == "PCIe扩展卡"
    assert parse_description("DEMO Ethernet Switch 24-Port")["fields"]["category_minor"] == "交换机"


def test_abbreviated_nvme_hdd_backplane_is_not_a_disk():
    for abbreviation in ("BKPLN", "BCKPLN", "BACKPLANE"):
        parsed = parse_description(f"SPS-PCA NVMe HDD {abbreviation} DEMO Server")
        assert parsed["fields"]["category_major"] == "主板"
        assert parsed["fields"]["category_minor"] == "背板"
    assert parse_description("DEMO NVMe SSD 1TB")["fields"]["category_minor"] == "固态硬盘"
    assert (
        parse_description("SPS-PCA 24 SFF HDD BackplaneDemo 2000")["fields"]["category_minor"]
        == "背板"
    )


def test_dual_power_is_configuration_not_power_supply_product():
    parsed = parse_description("数据通信-H3C SecPath DEMO-异常流量清洗系统设备(双电源)-国内版")
    assert parsed["fields"]["category_minor"] == "网络安全设备"
    assert parse_description("服务器整机-双电源")["fields"].get("category_major") != "电源"
    assert (
        parse_description("HP Power Supply 750W AC Hot-Plug")["fields"]["category_major"] == "电源"
    )


def test_primary_product_wins_in_both_directions_of_compatibility_text():
    cases = [
        ("电源模块-750W-用于某型号交换机", "电源模块"),
        ("HP Power Supply 750W for Ethernet Switch", "电源模块"),
        ("光模块-10Gb/s-用于网卡", "光模块"),
        ("SFP+ Transceiver for Ethernet Adapter", "光模块"),
        ("网卡-SFP+-2端口", "网卡"),
        ("交换机-无电源无风扇", "交换机"),
        ("DDR4内存-适用于CPU计算板", "服务器内存"),
        ("电源模块-用于H3C交换机", "电源模块"),
    ]
    for description, expected in cases:
        parsed = parse_description(description)
        assert parsed["fields"]["category_minor"] == expected, description
    assert "brand" not in parse_description("电源模块-用于H3C交换机")["fields"]
