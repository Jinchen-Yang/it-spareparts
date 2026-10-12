"""固定版本原生元数据初始化只修改指定实例的显示属性。"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "nocodb_bootstrap", Path(__file__).parents[2] / "deploy/nocodb/bootstrap-native.py"
)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


def fixture_details(label="原字段"):
    details = {
        "pn_stock": {
            "id": "stock",
            "title": "pn_stock",
            "table_name": "pn_stock",
            "columns": [
                {"id": "pk", "column_name": "pn_id", "readonly": True, "pk": True},
                {"id": "pn", "column_name": "pn", "readonly": True},
                {"id": "img", "column_name": "attachments", "uidt": "JSON"},
            ],
        },
        "sheet_a": {
            "id": "sheet",
            "title": "sheet_a",
            "table_name": "sheet_a",
            "columns": [
                {"id": "raw", "column_name": "c01"},
                {"id": "unit", "column_name": "good_unit"},
                {
                    "id": "rel",
                    "column_name": None,
                    "uidt": "Links",
                    "colOptions": {"fk_related_model_id": "stock"},
                },
            ],
        },
    }
    return details, {
        "sheet_a": {"sheet_name": "备件明细", "columns": [{"column": 1, "label": label}]}
    }


def test_only_raw_columns_editable_and_relation_display_preserved():
    details, manifest = fixture_details()
    changes = {
        column: values for _, column, _, values in bootstrap.display_metadata(details, manifest)
    }
    assert changes["raw"]["readonly"] is False
    assert changes["pk"]["readonly"] is False
    assert changes["unit"]["readonly"] is True
    assert changes["rel"] == {"readonly": False, "title": "归属 PN", "pv": False}
    assert changes["pn"]["pv"] is True
    assert changes["img"]["uidt"] == "Attachment"


def test_metadata_update_refuses_another_compose_instance(monkeypatch):
    details, manifest = fixture_details()
    monkeypatch.setattr(
        bootstrap.subprocess,
        "check_output",
        lambda _: json.dumps(
            [{"Config": {"Labels": {"com.docker.compose.project": "production-unrelated"}}}, {}]
        ).encode(),
    )
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    with pytest.raises(RuntimeError, match="不属于指定"):
        bootstrap.configure_display_metadata(
            None,
            "base",
            details,
            {"pn_stock": "PN 库存", "sheet_a": "备件明细"},
            manifest,
            SimpleNamespace(
                metadata_container="db", app_container="app", origin="http://127.0.0.1:28287"
            ),
            "sandbox",
        )
    assert not calls


def test_untrusted_excel_label_cannot_terminate_metadata_sql_block(monkeypatch):
    details, manifest = fixture_details("原列'$display$;DROP TABLE innocent;--")
    inspect = [
        {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": "sandbox",
                    "com.docker.compose.service": service,
                }
            }
        }
        for service in ("nocodb-db", "nocodb")
    ]
    inspect[1]["NetworkSettings"] = {
        "Ports": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "28287"}]}
    }
    monkeypatch.setattr(
        bootstrap.subprocess, "check_output", lambda _: json.dumps(inspect).encode()
    )
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    bootstrap.configure_display_metadata(
        SimpleNamespace(request=lambda *a: {}),
        "base",
        details,
        {"pn_stock": "PN 库存", "sheet_a": "备件明细"},
        manifest,
        SimpleNamespace(
            metadata_container="db", app_container="app", origin="http://127.0.0.1:28287"
        ),
        "sandbox",
    )
    sql = next(k["input"].decode() for _, k in calls if "input" in k)
    assert "E'原列''$display$;DROP TABLE innocent;--'" in sql
    assert "DO $display$" not in sql
    for line in sql.splitlines():
        if line.startswith("DO "):
            marker = line.split(" ", 2)[1]
            assert line.count(marker) == 2
            assert "AND base_id=E'base'" in line
            assert "ROW_COUNT" in line
    assert calls[-1][0][0] == ["docker", "start", "app"]


@pytest.mark.parametrize("masked", [False, True])
def test_metadata_sync_failure_restores_schema_readonly_and_does_not_write_receipt(
    monkeypatch, tmp_path, masked
):
    env = tmp_path / "env"
    env.write_text("NOCODB_ADMIN_EMAIL=test@example.invalid\nNOCODB_ADMIN_PASSWORD=test-only\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"sheets": []}')
    receipt = tmp_path / "receipt.json"
    calls = []

    class API:
        def request(self, method, path, data=None):
            calls.append((method, path, data))
            if path == "/api/v2/meta/bases":
                return {"list": [{"title": "备件明细与 PN 库存", "id": "base"}]}
            if path.endswith("/sources"):
                return {"list": [{"id": "source", "alias": "Shop 独立表格投影"}]}
            if method == "GET":
                if masked:
                    return {"type": "pg", "config": {}, "is_meta": None, "is_local": False}
                return {
                    "config": {
                        "client": "pg",
                        "searchPath": ["shop_projection"],
                        "connection": {
                            "host": "nocodb-db",
                            "port": 5432,
                            "database": "shop_nocodb_projection",
                            "user": "projection_editor",
                        },
                    }
                }
            if "meta-diff" in path:
                raise RuntimeError("synthetic_network_failure")
            return {}

    monkeypatch.setattr(bootstrap, "NativeAPI", lambda *a: API())
    monkeypatch.setattr(bootstrap, "verify_instance", lambda *a: None)
    monkeypatch.setattr(bootstrap, "verify_source_connection", lambda *a: None)
    monkeypatch.setattr(
        "sys.argv",
        [
            "bootstrap",
            "--env-file",
            str(env),
            "--manifest",
            str(manifest),
            "--receipt",
            str(receipt),
        ],
    )
    with pytest.raises(RuntimeError, match="synthetic_network_failure"):
        bootstrap.main()
    assert calls[-1][2] == {"is_schema_readonly": True, "is_data_readonly": False}
    assert not receipt.exists()


@pytest.mark.parametrize(
    "source",
    [
        {"type": "pg", "config": {}},
        {"type": "pg", "config": None},
        {"type": "pg", "config": {"client": "pg", "searchPath": ["shop_projection"]}},
    ],
)
def test_masked_source_can_continue_to_actual_connection_verification(source):
    bootstrap.validate_source_type(source)


@pytest.mark.parametrize(
    "source",
    [
        {"type": "mysql", "config": {}},
        {"type": "pg", "config": {"client": "mysql"}},
        {"type": "pg", "config": {"searchPath": ["public"]}},
        {"type": "pg", "config": {}, "is_local": True},
        {"type": "pg", "config": {}, "is_meta": True},
        {"type": "pg", "config": "invalid"},
    ],
)
def test_unexpected_source_type_or_internal_database_is_refused(source):
    with pytest.raises(RuntimeError, match="类型与独立投影不一致"):
        bootstrap.validate_source_type(source)


@pytest.mark.parametrize("returncode,stdout", [(0, b"0"), (1, b"")])
def test_actual_connection_failure_is_closed_without_printing_raw_error(
    monkeypatch, returncode, stdout
):
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=b"synthetic-private-connection"
        ),
    )
    with pytest.raises(RuntimeError, match="独立投影不一致或无法验证") as error:
        bootstrap.verify_source_connection(
            SimpleNamespace(metadata_container="db"), "base", "source"
        )
    assert "synthetic-private-connection" not in str(error.value)
