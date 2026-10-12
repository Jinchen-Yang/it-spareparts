#!/usr/bin/env python3
"""为桥接已生成的独立投影配置 NocoDB 原生表、反向关联及好坏件汇总。

先运行 nocodb_worker --bootstrap，保存其无原格值的 JSON 输出为 --manifest。
此脚本配置独立 NocoDB 元数据，不连接 Shop 核心数据库。
固定版本不支持安全修改部分显示属性，因此初始化时短暂停止独立 NocoDB，
按表和字段 ID 更新显示元数据，再通过官方 API 创建汇总与视图。
口令只从仓库外环境文件读取，不写日志或回执。
"""

import argparse
import hashlib
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


class NativeAPI:
    def __init__(self, origin, email, password):
        self.origin = origin.rstrip("/")
        self.token = None
        self.token = self.request(
            "POST",
            "/api/v1/auth/user/signin",
            {
                "email": email,
                "password": password,
            },
        )["token"]

    def request(self, method, path, data=None):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["xc-auth"] = self.token
        request = urllib.request.Request(
            self.origin + path,
            data=json.dumps(data, ensure_ascii=False).encode() if data is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as error:
            # API 错误可能含连接参数，不能把原文打印至部署日志。
            body = error.read()
            try:
                code = json.loads(body).get("error", "request_failed")
            except (ValueError, AttributeError):
                code = "request_failed"
            raise RuntimeError(
                f"NocoDB {method} {path}: HTTP {error.code}, {str(code)[:80]}"
            ) from None


LABELS = {
    "pn_id": "商品编号",
    "pn": "实收 PN",
    "good_units": "已同步明细好件数",
    "bad_units": "已同步明细坏件数",
    "shop_good_qty": "当前好件库存",
    "shop_bad_qty": "当前坏件库存",
    "adjustment_good_qty": "其他好件库存变动",
    "adjustment_bad_qty": "其他坏件库存变动",
    "sync_status": "同步状态",
    "attachments": "商品图片",
    "original_url": "打开商品图库",
    "updated_at": "更新时间",
    "row_id": "原行编号",
    "source_row_number": "Excel 行号",
    "synced_pn_id": "已归属商品编号",
    "good_unit": "已同步好件",
    "bad_unit": "已同步坏件",
    "draft_version": "编辑版本",
    "processed_version": "已处理版本",
    "draft_updated_at": "编辑时间",
    "sync_error": "同步说明",
    "synced_at": "同步时间",
}
HIDDEN = {
    "pn_id",
    "row_id",
    "synced_pn_id",
    "draft_version",
    "processed_version",
    "draft_updated_at",
    "good_units",
    "bad_units",
    "updated_at",
}


def literal(value):
    if "\x00" in value:
        raise ValueError("元数据标签含空字符")
    return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def display_metadata(details, manifest):
    """只生成显示属性，物理表、字段和权限均保持原状。"""
    patches = []
    for name, detail in details.items():
        labels = LABELS.copy()
        if name != "pn_stock":
            used = set(labels.values())
            for column in manifest[name]["columns"]:
                label = column["label"] or f"无表头第 {column['column']} 列"
                if label in used:
                    label += f"（原表第 {column['column']} 列）"
                used.add(label)
                labels[f"c{int(column['column']):02}"] = label
        for column in detail["columns"]:
            physical = column.get("column_name") or ""
            # NocoDB bulk update 把 PK 放在 body 作为定位键，也检查 readonly。
            # PK 的写入禁止由数据库列权限保障；此处须允许它作为行定位参数。
            # 固定版把只读关联的展开按钮也禁掉，关联需可展开；FK 写入仍由列权拒绝。
            changes = {
                "readonly": not (
                    column.get("pk")
                    or column.get("uidt") in {"LinkToAnotherRecord", "Links"}
                    or (physical.startswith("c") and physical[1:].isdigit())
                )
            }
            if physical in labels:
                changes["title"] = labels[physical]
            if physical == "attachments":
                changes["uidt"] = "Attachment"
            elif physical == "original_url":
                changes["uidt"] = "URL"
            if column.get("uidt") in {"LinkToAnotherRecord", "Links"}:
                related = (column.get("colOptions") or {}).get("fk_related_model_id")
                match = next((n for n, d in details.items() if d["id"] == related), None)
                if name == "pn_stock" and match in manifest:
                    changes["title"] = manifest[match]["sheet_name"] + "原行"
                elif name != "pn_stock":
                    changes["title"] = "归属 PN"
            changes["pv"] = physical == ("pn" if name == "pn_stock" else "source_row_number")
            changes = {k: v for k, v in changes.items() if column.get(k) != v}
            if changes:
                patches.append((detail["id"], column["id"], physical, changes))
    return patches


def verify_instance(args, project):
    if not args.metadata_container or not args.app_container:
        raise RuntimeError("设置原生显示属性需要明确指定本 NocoDB 实例的元数据库及应用容器")
    info = json.loads(
        subprocess.check_output(
            [
                "docker",
                "inspect",
                args.metadata_container,
                args.app_container,
            ]
        )
    )
    for row, service in zip(info, ["nocodb-db", "nocodb"], strict=True):
        tags = row["Config"].get("Labels", {})
        if (
            tags.get("com.docker.compose.project") != project
            or tags.get("com.docker.compose.service") != service
        ):
            raise RuntimeError("容器不属于指定的独立 NocoDB compose 项目")
    origin = urlsplit(args.origin)
    ports = info[1]["NetworkSettings"].get("Ports", {}).get("8080/tcp") or []
    if (
        origin.scheme != "http"
        or origin.hostname != "127.0.0.1"
        or origin.path not in ("", "/")
        or origin.username
        or origin.query
        or origin.fragment
        or not any(p["HostIp"] == "127.0.0.1" and p["HostPort"] == str(origin.port) for p in ports)
    ):
        raise RuntimeError("API origin 必须是指定 NocoDB 容器的本机回环映射端口")


def verify_source_connection(args, base_id, source_id):
    # 官方 GET 可能遮罩整个 config；实际类型和连接均在元库验证。
    # 在已核对的专用元库内只比较布尔条件，不读取或打印口令。
    sql = (
        "SELECT count(*) FROM nc_sources_v2 s "
        "JOIN nc_integrations_v2 i ON i.id=s.fk_integration_id "
        "WHERE s.id="
        + literal(source_id)
        + " AND s.base_id="
        + literal(base_id)
        + " AND NOT coalesce(s.is_encrypted,false) AND NOT coalesce(i.is_encrypted,false)"
        + " AND NOT coalesce(s.is_meta,false) AND NOT coalesce(s.is_local,false)"
        + " AND s.type='pg' AND i.config::jsonb->>'client'='pg'"
        + " AND i.config::jsonb#>>'{connection,host}'='nocodb-db'"
        + " AND i.config::jsonb#>>'{connection,port}'='5432'"
        + " AND (CASE WHEN (s.config::jsonb#>'{connection}') ? 'database'"
        + " THEN s.config::jsonb#>>'{connection,database}'"
        + " ELSE i.config::jsonb#>>'{connection,database}' END)='shop_nocodb_projection'"
        + " AND i.config::jsonb#>>'{connection,user}'='projection_editor'"
        + " AND (CASE WHEN s.config::jsonb ? 'searchPath' THEN s.config::jsonb->'searchPath'"
        + " ELSE i.config::jsonb->'searchPath' END)='[\"shop_projection\"]'::jsonb;"
    )
    result = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            args.metadata_container,
            "psql",
            "-X",
            "-q",
            "-U",
            "nocodb_bootstrap",
            "-d",
            "shop_nocodb_meta",
            "-v",
            "ON_ERROR_STOP=1",
            "-At",
        ],
        input=sql.encode(),
        capture_output=True,
        check=False,
    )
    if result.returncode or result.stdout.strip() != b"1":
        raise RuntimeError("现有数据源实际连接与独立投影不一致或无法验证")


def validate_source_type(source):
    config = source.get("config")
    if config is not None and not isinstance(config, dict):
        raise RuntimeError("已有数据源类型与独立投影不一致")
    config = config or {}
    if (
        source.get("type") not in (None, "pg")
        or config.get("client") not in (None, "pg")
        or ("searchPath" in config and config["searchPath"] != ["shop_projection"])
        or source.get("is_meta")
        or source.get("is_local")
    ):
        raise RuntimeError("已有数据源类型与独立投影不一致")


def configure_display_metadata(api, base_id, details, labels, manifest, args, project):
    """独立实例初始化时修改显示元数据，不赋予表格编辑者 DDL 权限。"""
    pending = [t for n, t in details.items() if t["title"] != labels[n]]
    columns = display_metadata(details, manifest)
    if not pending and not columns:
        return
    verify_instance(args, project)
    sql = ["BEGIN;", "SET LOCAL lock_timeout='3s';", "SET LOCAL statement_timeout='15s';"]

    def guarded_update(table, assignments, conditions):
        # 每项都要求恰好命中一个已从本 base API 读取的对象。
        statement = f"UPDATE {table} SET {assignments} WHERE {conditions};"
        marker = "$display_" + hashlib.sha256(statement.encode()).hexdigest() + "$"
        while marker in statement:
            marker = marker[:-1] + "x$"
        return (
            "DO "
            + marker
            + " DECLARE changed integer; BEGIN "
            + statement
            + " GET DIAGNOSTICS changed = ROW_COUNT; IF changed <> 1 THEN "
            + "RAISE EXCEPTION 'Display metadata target changed'; END IF; END "
            + marker
            + ";"
        )

    for table in pending:
        sql.append(
            guarded_update(
                "nc_models_v2",
                "title=" + literal(labels[table["table_name"]]),
                "id="
                + literal(table["id"])
                + " AND base_id="
                + literal(base_id)
                + " AND table_name="
                + literal(table["table_name"]),
            )
        )
    for table_id, column_id, physical, changes in columns:
        assignments = ", ".join(
            k + "=" + (str(v).lower() if isinstance(v, bool) else literal(v))
            for k, v in changes.items()
        )
        sql.append(
            guarded_update(
                "nc_columns_v2",
                assignments,
                "id="
                + literal(column_id)
                + " AND base_id="
                + literal(base_id)
                + " AND fk_model_id="
                + literal(table_id)
                + (
                    " AND column_name=" + literal(physical)
                    if physical
                    else " AND column_name IS NULL"
                ),
            )
        )
    sql.append("COMMIT;")
    subprocess.run(
        ["docker", "stop", "--time", "30", args.app_container], check=True, capture_output=True
    )
    try:
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                args.metadata_container,
                "psql",
                "-U",
                "nocodb_bootstrap",
                "-d",
                "shop_nocodb_meta",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input="\n".join(sql).encode(),
            check=True,
            capture_output=True,
        )
    finally:
        subprocess.run(["docker", "start", args.app_container], check=True, capture_output=True)
    for _ in range(60):
        try:
            api.request("GET", "/api/v1/health")
            return
        except (OSError, RuntimeError):
            time.sleep(1)
    raise RuntimeError("NocoDB 未在预期时间恢复，请检查独立应用容器")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--origin", default="http://127.0.0.1:28287")
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--metadata-container")
    parser.add_argument("--app-container")
    args = parser.parse_args()
    env = dict(
        line.split("=", 1)
        for line in args.env_file.read_text().splitlines()
        if line and not line.startswith("#") and "=" in line
    )
    verify_instance(args, env.get("NOCODB_COMPOSE_PROJECT", "it-shop-nocodb"))
    sheets = json.loads(args.manifest.read_text())["sheets"]
    api = NativeAPI(args.origin, env["NOCODB_ADMIN_EMAIL"], env["NOCODB_ADMIN_PASSWORD"])
    title = "备件明细与 PN 库存"
    bases = api.request("GET", "/api/v2/meta/bases")["list"]
    matches = [base for base in bases if base["title"] == title]
    if len(matches) > 1:
        raise RuntimeError("发现重名原生工作区，停止以免修改错误目标")
    if matches:
        base = matches[0]
    else:
        base = api.request(
            "POST",
            "/api/v2/meta/bases",
            {
                "title": title,
                "external": True,
                "description": (
                    "一行明细代表一件实物；库存通过关联明细汇总。原字段修改自动校验并同步。"
                ),
                "sources": [
                    {
                        "alias": "Shop 独立表格投影",
                        "type": "pg",
                        "is_schema_readonly": True,
                        "is_data_readonly": False,
                        "inflection_column": "none",
                        "inflection_table": "none",
                        "config": {
                            "client": "pg",
                            "searchPath": ["shop_projection"],
                            "connection": {
                                "host": "nocodb-db",
                                "port": 5432,
                                "database": "shop_nocodb_projection",
                                "user": "projection_editor",
                                "password": env["NOCODB_PROJECTION_EDITOR_PASSWORD"],
                            },
                        },
                    }
                ],
            },
        )
    base_id = base["id"]
    sources = api.request("GET", f"/api/v2/meta/bases/{base_id}/sources")["list"]
    if len(sources) != 1 or sources[0].get("alias") != "Shop 独立表格投影":
        raise RuntimeError("现有工作区的数据源不匹配，停止以免修改其他连接")
    source_id = sources[0]["id"]
    actual_source = api.request("GET", f"/api/v2/meta/bases/{base_id}/sources/{source_id}")
    validate_source_type(actual_source)
    verify_source_connection(args, base_id, source_id)
    try:
        api.request(
            "PATCH",
            f"/api/v2/meta/bases/{base_id}/sources/{source_id}",
            {
                "config": {"client": "pg", "searchPath": ["shop_projection"]},
                "is_schema_readonly": False,
                "is_data_readonly": False,
            },
        )
        api.request("POST", f"/api/v1/db/meta/projects/{base_id}/meta-diff/{source_id}", {})
        required = {"pn_stock", *(sheet["table_name"] for sheet in sheets)}
        for _ in range(30):
            tables = api.request("GET", f"/api/v2/meta/bases/{base_id}/tables")["list"]
            by_name = {table["table_name"]: table for table in tables}
            if not required - by_name.keys():
                break
            time.sleep(1)
        if required - by_name.keys():
            raise RuntimeError("原生数据源尚未映射全部投影表，请先使用原生数据源同步元数据再重试")
        manifest = {item["table_name"]: item for item in sheets}
        table_labels = {
            name: "PN 库存" if name == "pn_stock" else manifest[name]["sheet_name"]
            for name in required
        }
        details = {
            name: api.request("GET", f"/api/v2/meta/tables/{by_name[name]['id']}")
            for name in required
        }
        configure_display_metadata(
            api,
            base_id,
            details,
            table_labels,
            manifest,
            args,
            env.get("NOCODB_COMPOSE_PROJECT", "it-shop-nocodb"),
        )
        details = {
            name: api.request("GET", f"/api/v2/meta/tables/{by_name[name]['id']}")
            for name in required
        }
        if any(
            detail["title"] != table_labels[name] for name, detail in details.items()
        ) or display_metadata(details, manifest):
            raise RuntimeError("原生显示元数据回读与配置不一致")
        stock = details["pn_stock"]
        rollups = []
        for sheet in sheets:
            detail = details[sheet["table_name"]]
            relation = next(
                (
                    column
                    for column in stock["columns"]
                    if column.get("uidt") in {"LinkToAnotherRecord", "Links"}
                    and column.get("colOptions", {}).get("fk_related_model_id") == detail["id"]
                ),
                None,
            )
            if not relation:
                raise RuntimeError("独立投影外键未生成原生反向关联，停止而不伪造关联")
            if sheet["sheet_name"] != "备件明细":
                continue
            for unit, label in [("good_unit", "好件"), ("bad_unit", "坏件")]:
                total_title = f"{sheet['sheet_name']}·{label}"
                existing = next((c for c in stock["columns"] if c["title"] == total_title), None)
                source_col = next(c for c in detail["columns"] if c["column_name"] == unit)
                if not existing:
                    api.request(
                        "POST",
                        f"/api/v2/meta/tables/{stock['id']}/columns",
                        {
                            "uidt": "Rollup",
                            "title": total_title,
                            "column_name": total_title,
                            "fk_relation_column_id": relation["id"],
                            "fk_rollup_column_id": source_col["id"],
                            "rollup_function": "sum",
                        },
                    )
                rollups.append(total_title)
        # 用原生公式显示中文状态，原始状态仍用于同步和过滤。
        for name, detail in details.items():
            if not any(c["title"] == "处理状态" for c in detail["columns"]):
                api.request(
                    "POST",
                    f"/api/v2/meta/tables/{detail['id']}/columns",
                    {
                        "uidt": "Formula",
                        "title": "处理状态",
                        "column_name": "处理状态",
                        "formula_raw": 'SWITCH({同步状态}, "synced", "已同步", '
                        '"pending", "待同步", '
                        '"error", "需修正", "not_in_inventory", "不计库存", '
                        '"inactive", "仅历史编号", "待检查")',
                    },
                )
        details = {
            name: api.request("GET", f"/api/v2/meta/tables/{detail['id']}")
            for name, detail in details.items()
        }
        # 隐藏内部 UUID/版本列；数据库权限始终保护派生字段。
        for name, detail in details.items():
            for view in detail.get("views", []):
                if view.get("type") != 3:
                    continue
                if view.get("title") != table_labels[name]:
                    api.request(
                        "PATCH", f"/api/v2/meta/views/{view['id']}", {"title": table_labels[name]}
                    )
                result = api.request("GET", f"/api/v2/meta/grids/{view['id']}/grid-columns")
                columns = result if isinstance(result, list) else result["list"]
                hidden_ids = {
                    c["id"]
                    for c in detail["columns"]
                    if c.get("column_name") in HIDDEN | {"sync_status"}
                }
                preferred = (
                    [
                        "实收 PN",
                        "商品图片",
                        "备件明细原行",
                        "备件明细·好件",
                        "备件明细·坏件",
                        "当前好件库存",
                        "当前坏件库存",
                        "其他好件库存变动",
                        "其他坏件库存变动",
                        "打开商品图库",
                        "处理状态",
                    ]
                    if name == "pn_stock"
                    else ["Excel 行号", "归属 PN", "处理状态", "同步说明"]
                )
                ordered = sorted(
                    detail["columns"],
                    key=lambda c: (
                        preferred.index(c["title"])
                        if c["title"] in preferred
                        else len(preferred) + (c.get("order") or 0)
                    ),
                )
                positions = {c["id"]: i + 1 for i, c in enumerate(ordered)}
                for column in columns:
                    update = {
                        "show": column["fk_column_id"] not in hidden_ids,
                        "order": positions[column["fk_column_id"]],
                    }
                    api.request("PATCH", f"/api/v2/meta/grid-columns/{column['id']}", update)
                if name == "pn_stock":
                    status_id = next(
                        c["id"] for c in detail["columns"] if c.get("column_name") == "sync_status"
                    )
                    filters = api.request("GET", f"/api/v2/meta/views/{view['id']}/filters")["list"]
                    if not any(
                        f.get("fk_column_id") == status_id
                        and f.get("comparison_op") == "eq"
                        and f.get("value") == "synced"
                        for f in filters
                    ):
                        api.request(
                            "POST",
                            f"/api/v2/meta/views/{view['id']}/filters",
                            {
                                "fk_column_id": status_id,
                                "comparison_op": "eq",
                                "value": "synced",
                            },
                        )
        receipt = {
            "base_id": base_id,
            "tables": {name: t["id"] for name, t in details.items()},
            "native_rollups": rollups,
            "url": f"/nc/{base_id}/{stock['id']}",
        }
    finally:
        api.request(
            "PATCH",
            f"/api/v2/meta/bases/{base_id}/sources/{source_id}",
            {
                "is_schema_readonly": True,
                "is_data_readonly": False,
            },
        )
    restored = api.request("GET", f"/api/v2/meta/bases/{base_id}/sources/{source_id}")
    if restored.get("is_schema_readonly") is not True:
        raise RuntimeError("原生数据源只读结构保护未恢复，不写成功回执")
    args.receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
