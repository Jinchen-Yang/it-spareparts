"""PN 主数据客户端：只走 httpx MockTransport，不访问真实网络。"""

from urllib.parse import quote

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.services.itsp_catalog import itsp_spec_key
from app.services.itsp_pn_master import (
    ItsPpPnMaster,
    PnMasterConflict,
    PnMasterUnavailable,
    apply_write_to_snapshot,
    build_pn_master_client,
    build_write_payload,
    detail_as_snapshot,
    map_detail,
    pn_master_base_url,
)

BASE = "https://itsp.example/api/integrations/pn-master"
ACTOR = "张三"


def client(handler):
    return ItsPpPnMaster(BASE, "secret", transport=httpx.MockTransport(handler))


def part_detail(part_id=1, version="v2"):
    return {
        "part_id": part_id,
        "pn_std": "ABC",
        "status": "active",
        "merged_into_id": None,
        "version": version,
        "fields": {
            "description": "描述",
            "brand": "H3C",
            "manufacturer": "新华三",
            "summary": "简介",
            "category_major": "网络设备",
            "category_minor": "交换机",
        },
        "specs": {"capacity": {"value": "16 GB", "unit": None, "source": "manual"}},
    }


def test_base_url_reuses_catalog_host_and_replaces_endpoint_path():
    assert pn_master_base_url("https://itsp.example/api/integrations/resale/parts") == BASE
    assert (
        pn_master_base_url("https://itsp.example/prefix/api/integrations/resale/parts")
        == "https://itsp.example/prefix/api/integrations/pn-master"
    )


def test_build_client_requires_token_and_url():
    settings = Settings(
        itsp_catalog_url="https://itsp.example/api/integrations/resale/parts",
        itsp_pn_master_token=SecretStr(""),
    )
    with pytest.raises(PnMasterUnavailable, match="主数据写入未配置"):
        build_pn_master_client(settings)
    settings.itsp_pn_master_token = SecretStr("secret")
    assert build_pn_master_client(settings).url == BASE


def test_write_retries_same_request_id_and_url_encodes_actor():
    request_ids, actors = [], []

    def handler(request):
        request_ids.append(request.headers["X-Request-Id"])
        actors.append(request.headers["X-Actor-User"])
        if len(request_ids) < 3:
            raise httpx.ConnectError("网络中断", request=request)
        return httpx.Response(
            200, json={"part_id": 1, "pn_std": "ABC", "version": "v2", "updated": ["brand"]}
        )

    result = client(handler).patch_part(
        1, baseline_version="v1", fields={"brand": "H3C"}, actor_user=ACTOR
    )
    assert result["version"] == "v2"
    assert len(request_ids) == 3 and len(set(request_ids)) == 1
    assert actors == [quote(ACTOR)] * 3


def test_write_does_not_retry_explicit_conflict():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            409,
            json={"detail": {"code": "version_conflict", "current_version": "v9"}},
        )

    with pytest.raises(PnMasterConflict) as failure:
        client(handler).patch_part(
            1, baseline_version="v1", fields={"brand": "H3C"}, actor_user=ACTOR
        )
    assert failure.value.current_version == "v9"
    assert len(calls) == 1


def test_write_unavailable_response_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503, json={"detail": "未启用"})

    with pytest.raises(PnMasterUnavailable):
        client(handler).put_specs(
            1, baseline_version="v1", specs={"capacity": None}, actor_user=ACTOR
        )
    assert len(calls) == 1


def test_batch_get_and_changes_validate_contract_shape():
    def handler(request):
        if request.url.path.endswith("/parts/batch-get"):
            return httpx.Response(200, json={"items": [part_detail()], "missing": [2]})
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "part_id": 1,
                        "pn_std": "ABC",
                        "status": "active",
                        "version": "v2",
                    }
                ],
                "has_more": False,
                "next_cursor": "cursor-1",
            },
        )

    master = client(handler)
    batch = master.batch_get([1, 2], actor_user=ACTOR)
    assert batch["missing"] == [2]
    changes = master.changes(None, 500, actor_user=ACTOR)
    assert changes["next_cursor"] == "cursor-1"


def test_payload_maps_known_specs_and_keeps_unknown_keys_local():
    fields, specs, unmapped = build_write_payload(
        {
            "brand": "H3C",
            "summary": "描述",
            "specs": {"capacity": None, "容量": "16 GB", "未知参数": "x"},
        }
    )
    assert fields == {"brand": "H3C", "summary": "描述"}
    assert specs == {
        "capacity": {"value": "16 GB", "unit": "GB", "numeric_value": None}
    }
    assert unmapped == ["未知参数"]


def test_spec_key_reverse_handles_aliases_and_memory_speed():
    assert itsp_spec_key("容量") == "capacity"
    assert itsp_spec_key("核心数") == "核心数"
    assert itsp_spec_key("速率") == "speed"
    assert itsp_spec_key("速度等级") == "speed"
    assert itsp_spec_key("未知参数") is None


def test_detail_snapshot_reuses_existing_mapping():
    snapshot = detail_as_snapshot(part_detail())
    assert snapshot["description"] == "描述"
    assert snapshot["summary"] == "简介"
    assert snapshot["manufacturer"] == "新华三"
    assert snapshot["categoryMajor"] == "网络设备"
    assert snapshot["specs"][0]["key"] == "capacity"
    assert map_detail(part_detail())["fields"]["summary"] == "简介"


def test_apply_write_to_snapshot_updates_fields_specs_and_version():
    old = {
        "status": "exact",
        "part_id": 1,
        "pn": "ABC",
        "fields": {"brand": "旧品牌", "summary": "旧描述", "specs": {"容量": "8 GB"}},
        "spec_details": {"容量": {"raw_key": "capacity"}},
        "sales_record_count": 3,
        "pn_master_version": "v1",
    }
    updated = apply_write_to_snapshot(
        old,
        fields={"brand": "H3C", "summary": "新描述"},
        written_field_keys=["brand", "summary"],
        changed_spec_names=["容量"],
        specs_response={
            "part_id": 1,
            "version": "v3",
            "specs": {"capacity": {"value": "16 GB", "unit": "GB", "source": "manual"}},
        },
        version="v3",
        checked_at="2026-10-24T00:00:00+00:00",
    )
    assert updated["fields"]["brand"] == "H3C"
    assert updated["fields"]["summary"] == "新描述"
    assert updated["fields"]["specs"] == {"容量": "16 GB"}
    assert updated["spec_details"]["容量"]["raw_key"] == "capacity"
    assert updated["pn_master_version"] == "v3"
    assert updated["sales_record_count"] == 3


def test_payload_preserves_other_upstream_manual_specs():
    snapshot = {
        "fields": {"specs": {"容量": "8 GB", "接口": "SAS", "转速": "10K"}},
        "spec_details": {
            "容量": {"upstream_source": "manual"},
            "接口": {"upstream_source": "auto"},
            "转速": {"upstream_source": "manual"},
        },
    }
    _, specs, unmapped = build_write_payload({"specs": {"容量": "16 GB"}}, snapshot)
    assert specs == {
        "capacity": {"value": "16 GB", "unit": "GB", "numeric_value": None},
        "rpm": {"value": "10K", "unit": "RPM", "numeric_value": None},
    }
    assert unmapped == []


def test_shop_summary_prefers_nonempty_summary_and_falls_back_to_description():
    from app.services.itsp_catalog import map_snapshot

    mapped = map_snapshot(
        {"partId": 1, "pnStd": "ABC", "description": "旧描述", "summary": "新简介"}
    )
    assert mapped["fields"]["summary"] == "新简介"
    fallback = map_snapshot(
        {"partId": 1, "pnStd": "ABC", "description": "旧描述", "summary": None}
    )
    assert fallback["fields"]["summary"] == "旧描述"
    empty = map_snapshot(
        {"partId": 1, "pnStd": "ABC", "description": None, "summary": ""}
    )
    assert "summary" not in empty["fields"]


def test_bad_request_is_not_retried():
    from app.services.itsp_pn_master import PnMasterBadRequest

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(422, json={"detail": {"code": "bad_cursor"}})

    with pytest.raises(PnMasterBadRequest):
        client(handler).changes("bad-cursor", 500, actor_user=ACTOR)
    assert len(calls) == 1


def test_changes_uses_since_and_keeps_after_opaque():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(
            200, json={"items": [], "has_more": False, "next_cursor": None}
        )

    master = client(handler)
    master.changes(limit=500, since="2026-10-24T07:50:00+00:00", actor_user=ACTOR)
    master.changes("opaque-cursor", 500, actor_user=ACTOR)
    assert seen == [
        {"limit": "500", "since": "2026-10-24T07:50:00+00:00"},
        {"limit": "500", "after": "opaque-cursor"},
    ]
    with pytest.raises(ValueError, match="互斥"):
        master.changes("opaque-cursor", 500, since="2026-10-24T07:50:00+00:00", actor_user=ACTOR)


def test_patch_without_updated_is_protocol_error():
    def handler(request):
        return httpx.Response(
            200, json={"part_id": 1, "pn_std": "ABC", "version": "v2"}
        )

    with pytest.raises(PnMasterUnavailable, match="主数据响应异常"):
        client(handler).patch_part(
            1, baseline_version="v1", fields={"brand": "H3C"}, actor_user=ACTOR
        )


def test_applied_field_keys_only_trusts_updated():
    from app.services.itsp_pn_master import applied_field_keys

    assert applied_field_keys(
        {"updated": ["brand", "summary", "specs.capacity"]},
        {"brand": "H3C", "summary": "简介", "manufacturer": "新华三"},
    ) == ["brand", "summary"]
    with pytest.raises(PnMasterUnavailable, match="主数据响应异常"):
        applied_field_keys({"locked_fields": ["brand"]}, {"brand": "H3C"})


def test_conflict_error_body_is_read_from_stream():
    from app.services.itsp_pn_master import PnMasterRejected

    def handler(request):
        return httpx.Response(
            409,
            json={
                "detail": {
                    "code": "near_duplicate",
                    "near_duplicates": [{"pn_std": "NEAR", "reason": "归一化后完全相同"}],
                }
            },
        )

    with pytest.raises(PnMasterRejected) as failure:
        client(handler).create_part(
            pn_std="NEW", fields={}, specs={}, force=False, actor_user=ACTOR
        )
    assert failure.value.status == 409
    assert failure.value.code == "near_duplicate"
    assert failure.value.detail["near_duplicates"][0]["pn_std"] == "NEAR"


def test_build_client_prefers_explicit_base_url():
    settings = Settings(
        itsp_base_url="http://127.0.0.1:18101",
        itsp_pn_master_token=SecretStr("secret"),
    )
    assert (
        build_pn_master_client(settings).url
        == "http://127.0.0.1:18101/api/integrations/pn-master"
    )


def test_normalize_spec_units_keeps_delete_rows_and_unknown_keys():
    from app.services.itsp_pn_master import normalize_spec_units

    assert normalize_spec_units(
        {
            "capacity": {"value": "1TB", "unit": None, "numeric_value": None},
            "rpm": None,
            "unknown": {"value": "x", "unit": "U", "numeric_value": None},
        }
    ) == {
        "capacity": {"value": "1TB", "unit": "GB", "numeric_value": None},
        "rpm": None,
        "unknown": {"value": "x", "unit": "U", "numeric_value": None},
    }
