"""PN 主数据清洗：纯空壳判断、S2/S3 改绑、S4 来源过滤、S5 锁定分支与幂等键。

itsp 侧统一用 httpx.MockTransport 的有状态假实现，不访问真实网络。
"""

import csv
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4, uuid5

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import Settings
from app.models import (
    PN,
    SKU,
    AuditLog,
    CatalogPartLink,
    Image,
    ImportBatch,
    ImportRow,
    StockTxn,
    now_utc,
)
from app.services.itsp_catalog import ITSP_SPEC_UNITS
from app.services.itsp_pn_master import ItsPpPnMaster
from app.services.pn import normalize_pn
from app.services.pn_master_cleanse import (
    NAMESPACE,
    CleanseAssertionError,
    PnCleanse,
    is_pure_shell,
    main,
    request_id,
)

pytestmark = pytest.mark.postgres

BASE = "https://itsp.example/api/integrations/pn-master"
TOKEN = "secret"
_SPEC_KEYS = set(ITSP_SPEC_UNITS)
_FIELD_KEYS = (
    "description",
    "summary",
    "brand",
    "manufacturer",
    "category_major",
    "category_minor",
    "machine_or_part",
    "unit",
)


def _version(step: int) -> str:
    return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=step)).isoformat()


class FakeItsp:
    """有状态 itsp 假实现；覆盖清洗用到的读写接口。"""

    def __init__(self, *, include_locked=True):
        self.parts = {}
        self.aliases = {}
        self.near_duplicates = {}
        self.next_part_id = 5000
        self.next_alias_id = 1
        self.step = 0
        self.include_locked = include_locked
        self.write_requests = []
        self.request_ids = []
        self.request_bodies = []
        self.create_calls = 0
        self.hide_lookup = set()

    # ---------------------------------------------------------------- 构造
    def add_part(
        self,
        part_id,
        pn_std,
        *,
        status="active",
        merged_into_id=None,
        fields=None,
        specs=None,
        locked_fields=None,
        aliases=(),
    ):
        self.parts[part_id] = {
            "part_id": part_id,
            "pn_std": pn_std,
            "status": status,
            "merged_into_id": merged_into_id,
            "version": _version(self._bump()),
            "fields": {key: None for key in _FIELD_KEYS} | dict(fields or {}),
            "specs": dict(specs or {}),
            "locked_fields": list(locked_fields or []),
            "master_source": "import",
            "alias_ids": [],
        }
        for raw in aliases:
            self.add_alias(part_id, raw)
        return self.parts[part_id]

    def add_alias(self, part_id, pn_raw, *, status="active"):
        alias_id = self.next_alias_id
        self.next_alias_id += 1
        self.aliases[alias_id] = {
            "alias_id": alias_id,
            "pn_raw": pn_raw,
            "pn_std": self.parts[part_id]["pn_std"],
            "part_id": part_id,
            "source": "shop",
            "status": status,
        }
        self.parts[part_id]["alias_ids"].append(alias_id)
        return self.aliases[alias_id]

    def client(self):
        return ItsPpPnMaster(BASE, TOKEN, transport=httpx.MockTransport(self.handle))

    def _bump(self):
        self.step += 1
        return self.step

    def _touch(self, part):
        part["version"] = _version(self._bump())

    # ---------------------------------------------------------------- HTTP
    def handle(self, request: httpx.Request):
        path = request.url.path.replace("/api/integrations/pn-master", "")
        body = json.loads(request.content) if request.content else None
        method = request.method
        if method == "GET" and path.startswith("/changes"):
            return self._changes(request)
        if method == "GET" and path.startswith("/parts/"):
            return self._get_part(int(path.rsplit("/", 1)[-1]))
        if method == "POST" and path == "/parts/batch-get":
            items, missing = [], []
            for part_id in body["part_ids"]:
                if part_id in self.parts:
                    items.append(self._detail(self.parts[part_id]))
                else:
                    missing.append(part_id)
            return httpx.Response(200, json={"items": items, "missing": missing})
        if method == "POST" and path == "/parts/lookup":
            return self._lookup(body["pn_raw"])
        if method == "POST" and path == "/parts":
            return self._create(request, body)
        if method == "PATCH" and path.startswith("/parts/"):
            return self._patch(request, int(path.rsplit("/", 1)[-1]), body)
        if method == "PUT" and path.endswith("/specs"):
            return self._put_specs(request, int(path.split("/")[2]), body)
        if method == "POST" and path == "/parts/merge":
            return self._merge(request, body)
        if method == "POST" and path == "/aliases":
            return self._create_alias(request, body)
        return httpx.Response(404, json={"detail": {"code": "not_found"}})

    def _detail(self, part):
        detail = {
            "part_id": part["part_id"],
            "pn_std": part["pn_std"],
            "status": part["status"],
            "merged_into_id": part["merged_into_id"],
            "version": part["version"],
            "fields": dict(part["fields"]),
            "specs": {key: dict(value) for key, value in part["specs"].items()},
            "aliases": [dict(self.aliases[alias_id]) for alias_id in part["alias_ids"]],
            "master_source": part["master_source"],
        }
        if self.include_locked:
            detail["locked_fields"] = list(part["locked_fields"])
        return detail

    def _get_part(self, part_id):
        part = self.parts.get(part_id)
        if part is None:
            return httpx.Response(404, json={"detail": {"code": "not_found"}})
        return httpx.Response(200, json=self._detail(part))

    def _lookup(self, pn_raw):
        normalized = normalize_pn(pn_raw)
        if normalized in self.hide_lookup:
            return httpx.Response(
                200, json={"status": "not_found", "exact": None, "candidates": []}
            )
        matches = []
        kind = None
        for part in self.parts.values():
            if normalize_pn(part["pn_std"]) == normalized:
                matches.append(part)
                kind = "exact"
        if not matches:
            for alias in self.aliases.values():
                if normalize_pn(alias["pn_raw"]) == normalized:
                    matches.append(self.parts[alias["part_id"]])
                    kind = "alias"
        if len(matches) == 1:
            part = matches[0]
            status = "merged" if part["status"] == "merged" else kind
            return httpx.Response(
                200,
                json={
                    "status": status,
                    "exact": {
                        "part_id": part["part_id"],
                        "pn_std": part["pn_std"],
                        "status": part["status"],
                        "merged_into_id": part["merged_into_id"],
                    },
                    "candidates": [],
                },
            )
        return httpx.Response(
            200, json={"status": "not_found", "exact": None, "candidates": []}
        )

    def _create(self, request, body):
        self._record(request, body)
        self.create_calls += 1
        pn_std = body["pn_std"].strip().upper()
        for part in self.parts.values():
            if part["pn_std"].upper() == pn_std:
                return httpx.Response(
                    409,
                    json={
                        "detail": {
                            "code": "pn_exists",
                            "part_id": part["part_id"],
                            "status": part["status"],
                        }
                    },
                )
        near = self.near_duplicates.get(pn_std)
        if near and not body.get("force"):
            return httpx.Response(
                409,
                json={"detail": {"code": "near_duplicate", "near_duplicates": near}},
            )
        invalid = self._validate_specs(body.get("specs") or {})
        if invalid is not None:
            return invalid
        part_id = self.next_part_id
        self.next_part_id += 1
        fields = {key: body.get(key) for key in _FIELD_KEYS if key in body}
        part = self.add_part(
            part_id,
            pn_std,
            fields=fields,
            specs=body.get("specs") or {},
            locked_fields=[key for key, value in fields.items() if value is not None],
        )
        part["master_source"] = "shop"
        return httpx.Response(
            200,
            json={
                "created": True,
                "part_id": part_id,
                "pn_std": pn_std,
                "version": part["version"],
                "near_duplicates": [],
            },
        )

    def _patch(self, request, part_id, body):
        self._record(request, body)
        part = self.parts.get(part_id)
        if part is None:
            return httpx.Response(404, json={"detail": {"code": "not_found"}})
        if body["baseline_version"] != part["version"]:
            return httpx.Response(
                409,
                json={
                    "detail": {"code": "version_conflict", "current_version": part["version"]}
                },
            )
        updated = []
        for key, value in body.items():
            if key == "baseline_version":
                continue
            part["fields"][key] = value
            if key not in part["locked_fields"]:
                part["locked_fields"].append(key)
            updated.append(key)
        self._touch(part)
        return httpx.Response(
            200,
            json={
                "part_id": part_id,
                "pn_std": part["pn_std"],
                "version": part["version"],
                "updated": updated,
                "locked_fields": list(part["locked_fields"]),
            },
        )

    def _put_specs(self, request, part_id, body):
        self._record(request, body)
        part = self.parts.get(part_id)
        if part is None:
            return httpx.Response(404, json={"detail": {"code": "not_found"}})
        if body["baseline_version"] != part["version"]:
            return httpx.Response(
                409,
                json={
                    "detail": {"code": "version_conflict", "current_version": part["version"]}
                },
            )
        invalid = self._validate_specs(body["specs"])
        if invalid is not None:
            return invalid
        manual = {
            key: dict(item)
            for key, item in part["specs"].items()
            if item.get("source") == "manual"
        }
        for key, value in body["specs"].items():
            if value is None:
                manual.pop(key, None)
            else:
                manual[key] = {
                    "value": value["value"],
                    "unit": value["unit"],
                    "numeric_value": value.get("numeric_value"),
                    "source": "manual",
                }
        for key, item in part["specs"].items():
            if item.get("source") != "manual":
                manual[key] = item
        part["specs"] = manual
        self._touch(part)
        return httpx.Response(
            200,
            json={"part_id": part_id, "version": part["version"], "specs": part["specs"]},
        )

    @staticmethod
    def _validate_specs(specs):
        for key, item in specs.items():
            if key not in _SPEC_KEYS:
                return httpx.Response(400, json={"detail": {"message": "未知规格键"}})
            if item["unit"] != ITSP_SPEC_UNITS[key]:
                return httpx.Response(400, json={"detail": {"message": "规格单位非法"}})
        return None

    def _merge(self, request, body):
        self._record(request, body)
        source = self.parts[body["source_part_id"]]
        source["status"] = "merged"
        source["merged_into_id"] = body["target_part_id"]
        self._touch(source)
        return httpx.Response(
            200,
            json={
                "merge_log_id": 1,
                "source_part_id": body["source_part_id"],
                "target_part_id": body["target_part_id"],
            },
        )

    def _create_alias(self, request, body):
        self._record(request, body)
        for alias in self.aliases.values():
            if alias["pn_raw"] == body["pn_raw"]:
                return httpx.Response(
                    409,
                    json={
                        "detail": {
                            "code": "alias_exists",
                            "alias_id": alias["alias_id"],
                            "part_id": alias["part_id"],
                        }
                    },
                )
        alias = self.add_alias(body["part_id"], body["pn_raw"])
        return httpx.Response(200, json=alias)

    def _record(self, request, body):
        self.write_requests.append(request)
        self.request_ids.append(request.headers["X-Request-Id"])
        self.request_bodies.append(body)

    def _changes(self, request):
        params = request.url.params
        since = params.get("since")
        after = params.get("after")
        limit = int(params.get("limit", 200))
        ordered = sorted(self.parts.values(), key=lambda part: (part["version"], part["part_id"]))
        if since:
            stamp = datetime.fromisoformat(since)
            ordered = [
                part for part in ordered if datetime.fromisoformat(part["version"]) >= stamp
            ]
        if after:
            stamp, ident = after.split("|")
            ordered = [
                part
                for part in ordered
                if (part["version"], part["part_id"]) > (stamp, int(ident))
            ]
        page = ordered[:limit]
        has_more = len(ordered) > limit
        next_cursor = f"{page[-1]['version']}|{page[-1]['part_id']}" if page else None
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "part_id": part["part_id"],
                        "pn_std": part["pn_std"],
                        "status": part["status"],
                        "merged_into_id": part["merged_into_id"],
                        "version": part["version"],
                        "description": part["fields"].get("description"),
                        "brand": part["fields"].get("brand"),
                        "manufacturer": part["fields"].get("manufacturer"),
                        "summary": part["fields"].get("summary"),
                        "category_major": part["fields"].get("category_major"),
                        "category_minor": part["fields"].get("category_minor"),
                        "machine_or_part": part["fields"].get("machine_or_part"),
                        "unit": part["fields"].get("unit"),
                        "master_source": part["master_source"],
                        "is_excluded": False,
                    }
                    for part in page
                ],
                "has_more": has_more,
                "next_cursor": next_cursor,
            },
        )


def make_settings(postgres_settings):
    return Settings(
        database_url=postgres_settings.database_url.get_secret_value(),
        app_env="test",
        itsp_base_url="https://itsp.example",
        itsp_pn_master_token=SecretStr(TOKEN),
    )


def make_pn(
    session,
    user,
    display,
    *,
    active=True,
    manual=None,
    sources=None,
    specs=None,
    snapshot=None,
    good_qty=0,
    image_status=None,
    stock_txn=False,
    import_row=False,
):
    pn = PN(
        pn_norm=normalize_pn(display),
        pn_display=display,
        created_by=user.id,
        manual_catalog=manual or {},
        field_sources=sources or {},
        specs=specs or {},
        itsp_snapshot=snapshot or {},
        catalog_active=active,
    )
    pn.skus = [SKU(grade="good", qty_on_hand=good_qty), SKU(grade="bad")]
    session.add(pn)
    session.flush()
    if image_status:
        session.add(
            Image(
                pn_id=pn.id,
                file_no=1,
                filename="a.jpg",
                oss_key=f"k/{uuid4().hex}.jpg",
                width=1,
                height=1,
                bytes=1,
                content_type="image/jpeg",
                sha256=uuid4().hex,
                source="upload",
                status=image_status,
            )
        )
    if stock_txn:
        session.add(
            StockTxn(
                sku_id=pn.skus[0].id,
                kind="adjust",
                qty=0,
                balance_after=0,
                operator_id=user.id,
                reason="测试",
            )
        )
    if import_row:
        batch = ImportBatch(
            file_name="a.xlsx",
            file_sha256=uuid4().hex,
            adapter_version="test",
            rows=1,
            summary=[],
            created_by=user.id,
        )
        session.add(batch)
        session.flush()
        session.add(
            ImportRow(
                batch_id=batch.id,
                row_number=1,
                pn_norm=normalize_pn(display),
                grade="good",
                sku_id=pn.skus[0].id,
            )
        )
    session.flush()
    return pn


def add_link(session, part_id, pn, *, pn_std=None, status="active", merged_into=None):
    link = CatalogPartLink(
        source_namespace="itsp",
        part_id=part_id,
        pn_id=pn.id if pn is not None else None,
        pn_std=pn_std or (pn.pn_display if pn is not None else str(part_id)),
        status=status,
        merged_into_part_id=merged_into,
        upstream_updated_at=now_utc(),
        last_seen_at=now_utc(),
    )
    session.add(link)
    session.flush()
    return link


def runner(database, settings, fake, out, **kwargs):
    return PnCleanse(database.sessions, settings, fake.client(), out, **kwargs)


# ---------------------------------------------------------------- 单元


def test_request_id_is_deterministic_uuid5():
    key = "d9c8f7e6-0000-0000-0000-000000000001"
    value = request_id("S4", key)
    assert value == uuid5(NAMESPACE, f"S4:{key}")
    assert value == request_id("S4", key)
    assert value != request_id("S5", key)


def test_pure_shell_definition(postgres_database, users):
    database = postgres_database
    with database.sessions.begin() as session:
        user = users["admin"]
        empty = make_pn(session, user, "SHELL-NONE")
        assert is_pure_shell(session, session.get(PN, empty.id))
        with_stock = make_pn(session, user, "SHELL-STOCK", good_qty=1)
        assert not is_pure_shell(session, session.get(PN, with_stock.id))
        with_txn = make_pn(session, user, "SHELL-TXN", stock_txn=True)
        assert not is_pure_shell(session, session.get(PN, with_txn.id))
        with_image = make_pn(session, user, "SHELL-IMG", image_status="gallery")
        assert not is_pure_shell(session, session.get(PN, with_image.id))
        deleted_only = make_pn(session, user, "SHELL-DEL", image_status="deleted")
        assert is_pure_shell(session, session.get(PN, deleted_only.id))
        with_row = make_pn(session, user, "SHELL-ROW", import_row=True)
        assert not is_pure_shell(session, session.get(PN, with_row.id))
        with_manual = make_pn(session, user, "SHELL-MANUAL", manual={"brand": "H3C"})
        assert not is_pure_shell(session, session.get(PN, with_manual.id))


# ---------------------------------------------------------------- S2/S3


def test_s2_rebinds_and_clears_previous_link(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(
        8446, "HP惠普 331FLR 789897-001 629135-B21 629133-002", aliases=["789897-001"]
    )
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        real = make_pn(session, user, "789897-001")
        shell = make_pn(session, user, "HP惠普 331FLR 789897-001 629135-B21 629133-002")
        add_link(session, 3816, real, status="merged", merged_into=8446)
        add_link(session, 8446, shell)
        real_id, shell_id = real.id, shell.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s2()

    with database.sessions() as session:
        real = session.get(PN, real_id)
        shell = session.get(PN, shell_id)
        assert session.get(CatalogPartLink, ("itsp", 3816)).pn_id is None
        assert session.get(CatalogPartLink, ("itsp", 8446)).pn_id == real.id
        assert shell.catalog_active is False
        actions = {
            row.action
            for row in session.scalars(
                select(AuditLog).where(AuditLog.entity_id == real.id)
            )
        }
        assert "pn.cleanse_link_bind" in actions
        assert "pn.cleanse_link_unbind" in actions
        assert (
            session.scalar(
                select(AuditLog.id).where(
                    AuditLog.entity_id == shell.id,
                    AuditLog.action == "pn.cleanse_deactivate_shell",
                )
            )
            is not None
        )


def test_s3_rebinds_shell_and_registers_alias(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(9229, "G0508SDPSA-170200")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        real = make_pn(session, user, "G0508SDPSA_170200", image_status="gallery")
        shell = make_pn(session, user, "G0508SDPSA-170200")
        add_link(session, 9229, shell)
        real_id, shell_id = real.id, shell.id

    run = runner(database, settings, fake, tmp_path, d2_pairs=(("G0508SDPSA_170200", 9229),))
    run._run_s3()

    with database.sessions() as session:
        assert session.get(CatalogPartLink, ("itsp", 9229)).pn_id == real_id
        assert session.get(PN, shell_id).catalog_active is False
    assert any(alias["pn_raw"] == "G0508SDPSA_170200" for alias in fake.aliases.values())


def test_s3_non_shell_is_untouched_and_conflicted(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(8485, "V100 PCIE 16G")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        make_pn(session, user, "V100-PCIE-16G", image_status="gallery")
        holder = make_pn(session, user, "V100 PCIE 16G", image_status="gallery")
        add_link(session, 8485, holder)
        holder_id = holder.id

    run = runner(database, settings, fake, tmp_path, d2_pairs=(("V100-PCIE-16G", 8485),))
    run._run_s3()
    run._write_manifests()

    with database.sessions() as session:
        assert session.get(CatalogPartLink, ("itsp", 8485)).pn_id == holder_id
        assert session.get(PN, holder_id).catalog_active is True
    rows = list(csv.DictReader((tmp_path / "conflicts.csv").open(encoding="utf-8-sig")))
    assert len(rows) == 1 and rows[0]["part_id"] == "8485"
    assert not fake.write_requests


# ---------------------------------------------------------------- S4


def test_s4_filters_ai_fields_and_uses_canonical_spec_unit(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        pn = make_pn(
            session,
            user,
            "CLEANSE-S4-001",
            manual={"brand": "人工品牌", "manufacturer": "人工制造商"},
            sources={
                "brand": {"source": "manual", "value": "人工品牌"},
                "manufacturer": {"source": "manual", "value": "人工制造商"},
                "category_major": {"source": "excel", "value": "Excel品类"},
                "summary": {"source": "ai", "value": "AI 简介"},
                "specs.容量": {"source": "excel"},
                "specs.接口": {"source": "ai"},
            },
            specs={"容量": "1.6TB", "接口": "SAS"},
        )
        pn_id = pn.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s4()

    body = fake.request_bodies[-1]
    assert body["pn_std"] == "CLEANSE-S4-001"
    assert body["brand"] == "人工品牌"
    assert body["manufacturer"] == "人工制造商"
    assert body["category_major"] == "Excel品类"
    assert "summary" not in body
    assert body["specs"] == {
        "capacity": {"value": "1.6TB", "unit": "GB", "numeric_value": None}
    }
    assert fake.request_ids[-1] == str(request_id("S4", pn_id))
    with database.sessions() as session:
        pn = session.scalar(select(PN).where(PN.id == pn_id))
        assert not pn.manual_catalog


def test_s4_near_duplicate_goes_to_manual_list(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.near_duplicates["CLEANSE-S4-NEAR"] = [
        {"pn_std": "CLEANSE-S4-OLD", "description": "候选", "reason": "归一化后完全相同"}
    ]
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        pn = make_pn(session, user, "CLEANSE-S4-NEAR")
        pn_id = pn.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s4()
    run._write_manifests()

    with database.sessions() as session:
        assert (
            session.scalar(select(CatalogPartLink).where(CatalogPartLink.pn_id == pn_id))
            is None
        )
    rows = list(
        csv.DictReader((tmp_path / "near_duplicates.csv").open(encoding="utf-8-sig"))
    )
    assert rows and rows[0]["候选PN"] == "CLEANSE-S4-OLD"


def test_s4_pn_exists_active_binds_and_tombstone_conflicts(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7001, "CLEANSE-EXISTS")
    fake.add_part(7002, "CLEANSE-TOMB", status="merged", merged_into_id=7001)
    # 隐藏 lookup 的 exact 结果，专门覆盖 create 返回 409 的兜底分支。
    fake.hide_lookup.update({"CLEANSE-EXISTS", "CLEANSE-TOMB"})
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        user = users["admin"]
        active = make_pn(session, user, "CLEANSE-EXISTS")
        tomb = make_pn(session, user, "CLEANSE-TOMB")
        active_id, tomb_id = active.id, tomb.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s4()
    run._write_manifests()

    with database.sessions() as session:
        assert session.get(CatalogPartLink, ("itsp", 7001)).pn_id == active_id
        assert (
            session.scalar(select(CatalogPartLink).where(CatalogPartLink.pn_id == tomb_id))
            is None
        )
    conflicts = list(
        csv.DictReader((tmp_path / "conflicts.csv").open(encoding="utf-8-sig"))
    )
    assert any(row["商品ID"] == str(tomb_id) for row in conflicts)


# ---------------------------------------------------------------- S5


def _seed_s5(database, users, fake):
    fake.add_part(
        5416,
        "CLEANSE-S5",
        fields={
            "brand": None,
            "manufacturer": "同值制造商",
            "category_major": "itsp品类",
            "category_minor": "itsp二级",
            "summary": None,
            "description": None,
        },
        specs={
            "cache": {
                "value": "128MB",
                "unit": "MB",
                "numeric_value": "128",
                "source": "manual",
            }
        },
        locked_fields=["manufacturer", "category_major"],
    )
    with database.sessions.begin() as session:
        pn = make_pn(
            session,
            users["admin"],
            "CLEANSE-S5",
            manual={
                "brand": "shop品牌",
                "manufacturer": "同值制造商",
                "category_major": "shop品类",
                "category_minor": "shop二级",
                "summary": "shop简介",
                "specs": {"缓存": "128MB", "容量": "1.6TB"},
            },
        )
        add_link(session, 5416, pn)
        return pn.id


def test_s5_four_cases(postgres_database, users, postgres_settings, tmp_path):
    database = postgres_database
    fake = FakeItsp()
    settings = make_settings(postgres_settings)
    pn_id = _seed_s5(database, users, fake)

    run = runner(database, settings, fake, tmp_path)
    run._run_s5({})
    run._write_manifests()

    patches = [
        body for request, body in zip(fake.write_requests, fake.request_bodies)
        if request.method == "PATCH"
    ]
    assert len(patches) == 1
    assert patches[0]["brand"] == "shop品牌"
    assert patches[0]["category_minor"] == "shop二级"
    assert patches[0]["summary"] == "shop简介"
    assert "manufacturer" not in patches[0]
    puts = [
        body for request, body in zip(fake.write_requests, fake.request_bodies)
        if request.method == "PUT"
    ]
    assert len(puts) == 1
    assert puts[0]["specs"]["capacity"] == {
        "value": "1.6TB",
        "unit": "GB",
        "numeric_value": None,
    }
    assert puts[0]["specs"]["cache"]["value"] == "128MB"
    with database.sessions() as session:
        pn = session.get(PN, pn_id)
        assert set(pn.manual_catalog) == {"category_major"}
    conflicts = list(
        csv.DictReader((tmp_path / "manual_conflicts.csv").open(encoding="utf-8-sig"))
    )
    assert len(conflicts) == 1
    assert conflicts[0]["字段"] == "一级品类"
    assert conflicts[0]["itsp 的值"] == "itsp品类"
    assert conflicts[0]["shop 的值"] == "shop品类"
    assert conflicts[0]["裁决（填 itsp / shop / 自定义新值）"] == ""


def test_s5_decisions_apply_and_resolve(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(
        5417,
        "CLEANSE-S5D",
        fields={
            "brand": "itsp品牌",
            "category_major": "itsp品类",
            "summary": None,
            "description": "itsp描述",
        },
        locked_fields=["brand", "category_major", "description"],
    )
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(
            session,
            users["admin"],
            "CLEANSE-S5D",
            manual={"brand": "shop品牌", "category_major": "shop品类", "summary": "shop简介"},
        )
        add_link(session, 5417, pn)
        pn_id = pn.id
    decisions = tmp_path / "decisions.csv"
    with decisions.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "序号",
                "PN",
                "字段",
                "itsp 的值",
                "shop 的值",
                "裁决（填 itsp / shop / 自定义新值）",
                "备注",
            ]
        )
        writer.writerow([1, "CLEANSE-S5D", "品牌", "itsp品牌", "shop品牌", "自定义品牌", ""])
        writer.writerow([2, "CLEANSE-S5D", "一级品类", "itsp品类", "shop品类", "shop", ""])
        writer.writerow([3, "CLEANSE-S5D", "描述", "itsp描述", "shop简介", "itsp", ""])

    run = runner(database, settings, fake, tmp_path)
    run._run_s5(run._read_decisions(decisions))
    run._write_manifests()

    patches = [
        body for request, body in zip(fake.write_requests, fake.request_bodies)
        if request.method == "PATCH"
    ]
    assert len(patches) == 1
    assert patches[0]["brand"] == "自定义品牌"
    assert patches[0]["category_major"] == "shop品类"
    assert "summary" not in patches[0]
    with database.sessions() as session:
        assert not session.get(PN, pn_id).manual_catalog
    assert run.manual_conflicts == []


def test_s5_unknown_lock_is_conservative(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp(include_locked=False)
    fake.add_part(5418, "CLEANSE-S5U", fields={"brand": "itsp品牌"})
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-S5U", manual={"brand": "shop品牌"})
        add_link(session, 5418, pn)

    run = runner(database, settings, fake, tmp_path)
    run._run_s5({})
    run._write_manifests()

    assert not fake.write_requests
    assert len(run.manual_conflicts) == 1
    assert run.counts["s5_locked_fields_missing"] == 1


# ---------------------------------------------------------------- 只读与断言


def test_plan_writes_nothing(postgres_database, users, postgres_settings, tmp_path):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(255294, "0302A6DE")
    fake.add_part(7407, "0231A8K1")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        real = make_pn(session, users["admin"], "789897-001")
        shell = make_pn(
            session, users["admin"], "HP惠普 331FLR 789897-001 629135-B21 629133-002"
        )
        add_link(session, 3816, real, status="merged", merged_into=8446)
        add_link(session, 8446, shell)
        make_pn(session, users["admin"], "CLEANSE-PLAN-001")

    run = runner(database, settings, fake, tmp_path)
    run.plan()

    assert not fake.write_requests
    with database.sessions() as session:
        assert session.query(AuditLog).count() == 0
        assert session.query(CatalogPartLink).count() == 2
    assert (tmp_path / "before.json").exists()
    assert (tmp_path / "plan.json").exists()
    assert (tmp_path / "REPORT.md").exists()


def test_assert_detects_stock_change(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-ASSERT", good_qty=1)
        good_sku = pn.skus[0]
        good_sku_id = good_sku.id
    run = runner(database, settings, fake, tmp_path)
    run.before_payload = {
        "shop": {
            "stock": {"good": 1, "bad": 0},
            "images": {},
            "links_to_inactive_parts": [],
        },
        "itsp": {"active": 0, "merged": 0},
    }
    with database.sessions.begin() as session:
        session.get(SKU, good_sku_id).qty_on_hand = 2
    after = {
        "shop": {
            "stock": {"good": 2, "bad": 0},
            "images": {},
            "links_to_inactive_parts": [],
        }
    }
    with pytest.raises(CleanseAssertionError):
        run._assert(after, {"active": 0, "merged": 0})


def test_main_returns_nonzero_on_assertion(
    postgres_database, users, postgres_settings, tmp_path, monkeypatch, capsys
):
    database = postgres_database
    fake = FakeItsp()
    settings = make_settings(postgres_settings)

    def explode(self, **_kwargs):
        raise CleanseAssertionError(["库存合计变化"])

    monkeypatch.setattr(PnCleanse, "apply", explode)
    code = main(
        ["apply", "--out", str(tmp_path)],
        settings=settings,
        database=database,
        provider=fake.client(),
    )
    assert code == 1
    assert "断言失败" in capsys.readouterr().err


def test_apply_twice_is_idempotent(
    postgres_database, users, postgres_settings, tmp_path
):
    """完整 apply 两次：第二次零写动作，S7 断言仍通过。"""
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(255294, "0302A6DE")
    fake.add_part(7407, "0231A8K1")
    fake.add_part(
        8446, "HP惠普 331FLR 789897-001 629135-B21 629133-002", aliases=["789897-001"]
    )
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        real = make_pn(session, users["admin"], "789897-001")
        shell = make_pn(
            session, users["admin"], "HP惠普 331FLR 789897-001 629135-B21 629133-002"
        )
        add_link(session, 3816, real, status="merged", merged_into=8446)
        add_link(session, 8446, shell)
        make_pn(session, users["admin"], "CLEANSE-APPLY-001")

    first = runner(database, settings, fake, tmp_path / "first", d2_pairs=())
    first.apply()
    assert first.write_count > 0
    assert all(ok for _, ok, _ in first.assertions), first.assertions

    second = runner(database, settings, fake, tmp_path / "second", d2_pairs=())
    second.apply()
    assert second.write_count == 0
    assert all(ok for _, ok, _ in second.assertions), second.assertions
    journal = [
        json.loads(line)
        for line in (tmp_path / "second" / "journal.jsonl").read_text().splitlines()
    ]
    assert not [record for record in journal if record["write"]]


def test_s1_merges_itsp_and_mirrors_unbound_link(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(255294, "0302A6DE")
    fake.add_part(7407, "0231A8K1")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        source = make_pn(
            session,
            users["admin"],
            "0302A6DE",
            snapshot={"status": "exact", "part_id": 255294},
        )
        target = make_pn(session, users["admin"], "0231A8K1")
        source.merged_into_id = target.id
        add_link(session, 255294, None, status="active")
        source_id = source.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s1()

    assert fake.parts[255294]["status"] == "merged"
    assert fake.parts[255294]["merged_into_id"] == 7407
    assert fake.request_ids[-1] == str(request_id("S1", 255294))
    with database.sessions() as session:
        link = session.get(CatalogPartLink, ("itsp", 255294))
        assert link.status == "merged"
        assert link.merged_into_part_id == 7407
        assert (
            session.scalar(
                select(AuditLog.id).where(
                    AuditLog.entity_id == source_id,
                    AuditLog.action == "pn.cleanse_link_merge",
                )
            )
            is not None
        )


def test_force_create_default_and_csv_parser(tmp_path):
    from app.services.pn_master_cleanse import FORCE_CREATE_PNS

    assert "中兴R5300G4服务器整机" in FORCE_CREATE_PNS
    path = tmp_path / "force.csv"
    path.write_text("PN,备注\nCLEANSE-FORCE-1,x\nCLEANSE-FORCE-2,y\n", encoding="utf-8")
    assert PnCleanse._read_force_create(path) == {
        normalize_pn("CLEANSE-FORCE-1"),
        normalize_pn("CLEANSE-FORCE-2"),
    }
    headerless = tmp_path / "force-no-header.csv"
    headerless.write_text("PN-123\nCLEANSE-FORCE-3\n", encoding="utf-8")
    assert PnCleanse._read_force_create(headerless) == {
        normalize_pn("PN-123"),
        normalize_pn("CLEANSE-FORCE-3"),
    }


def test_s4_force_creates_default_d10_pn(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.near_duplicates["中兴R5300G4服务器整机"] = [
        {"pn_std": "中兴 R5300 G4 硬盘盘架", "description": "盘架", "reason": "归一化后完全相同"}
    ]
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "中兴R5300G4服务器整机")
        pn_id = pn.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s4()
    run._write_manifests()

    assert fake.create_calls == 2
    assert fake.request_bodies[0]["force"] is False
    assert fake.request_bodies[1]["force"] is True
    with database.sessions() as session:
        link = session.scalar(
            select(CatalogPartLink).where(CatalogPartLink.pn_id == pn_id)
        )
        assert link is not None and link.status == "active"
    assert run.counts["s4_force_create"] == 1
    assert fake.parts[link.part_id]["pn_std"] == "中兴R5300G4服务器整机"


def test_s4_lookup_precheck_binds_without_post(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7001, "CLEANSE-LOOKUP")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-LOOKUP")
        pn_id = pn.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s4()

    assert fake.create_calls == 0
    with database.sessions() as session:
        assert session.get(CatalogPartLink, ("itsp", 7001)).pn_id == pn_id


def test_s4_near_dup_decisions_four_cases(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7201, "DECISION-TARGET-1")
    fake.add_part(7202, "DECISION-TARGET-2")
    fake.add_part(7203, "DECISION-TARGET-3")
    fake.near_duplicates.update(
        {
            "CLEANSE-DEC-A": [{"pn_std": "NEAR-A", "description": "a", "reason": "x"}],
            "CLEANSE-DEC-B": [{"pn_std": "NEAR-B", "description": "b", "reason": "x"}],
            "CLEANSE-DEC-C": [{"pn_std": "NEAR-C", "description": "c", "reason": "x"}],
            "CLEANSE-DEC-D": [{"pn_std": "NEAR-D", "description": "d", "reason": "x"}],
            "CLEANSE-DEC-E": [{"pn_std": "NEAR-E", "description": "e", "reason": "x"}],
            "CLEANSE-DEC-F": [{"pn_std": "NEAR-F", "description": "f", "reason": "x"}],
        }
    )
    settings = make_settings(postgres_settings)
    products = {}
    with database.sessions.begin() as session:
        for name in ("A", "B", "C", "D", "E", "F"):
            pn = make_pn(session, users["admin"], f"CLEANSE-DEC-{name}")
            products[name] = str(pn.id)

    decision_path = tmp_path / "near.csv"
    with decision_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "序号",
                "shop PN",
                "好件",
                "坏件",
                "shop 描述",
                "候选1 PN",
                "候选1 说明",
                "候选2 PN",
                "候选2 说明",
                "候选3 PN",
                "候选3 说明",
                "其余候选",
                "裁决（填：新建 / 候选1 / 候选2 / 候选3 / 其他已有PN）",
                "备注",
                "商品ID",
            ]
        )
        def write_decision(
            seq, pn, candidate_1, decision, product_id, candidate_2=""
        ):
            writer.writerow(
                [
                    seq,
                    pn,
                    0,
                    0,
                    "",
                    candidate_1,
                    "",
                    candidate_2,
                    "",
                    "",
                    "",
                    "",
                    decision,
                    "",
                    product_id,
                ]
            )

        write_decision(1, "CLEANSE-DEC-A", "NEAR-A", "新建", products["A"])
        write_decision(2, "CLEANSE-DEC-B", "DECISION-TARGET-1", "候选 1", products["B"])
        write_decision(3, "CLEANSE-DEC-C", "", "DECISION-TARGET-2", products["C"])
        write_decision(4, "CLEANSE-DEC-D", "MISSING-TARGET", "候选1", products["D"])
        write_decision(5, "CLEANSE-DEC-E", "NEAR-E", "", products["E"])
        write_decision(
            6, "CLEANSE-DEC-F", "", "候选 2", products["F"], "DECISION-TARGET-3"
        )

    entries = PnCleanse._read_near_dup_decisions(decision_path)
    run = runner(database, settings, fake, tmp_path, near_dup_decisions=entries)
    run._run_s4()
    run._write_manifests()

    assert fake.create_calls == 2  # A 的 force 新建 + E 的普通 near_duplicate
    with database.sessions() as session:
        links = {
            name: session.scalar(
                select(CatalogPartLink).where(CatalogPartLink.pn_id == products[name])
            )
            for name in products
        }
        assert links["A"] is not None and links["A"].status == "active"
        assert links["B"] is not None and links["B"].part_id == 7201
        assert links["C"] is not None and links["C"].part_id == 7202
        assert links["D"] is None
        assert links["E"] is None
        assert links["F"] is not None and links["F"].part_id == 7203
    assert any(alias["pn_raw"] == "CLEANSE-DEC-B" for alias in fake.aliases.values())
    assert any(alias["pn_raw"] == "CLEANSE-DEC-C" for alias in fake.aliases.values())
    conflicts = list(csv.DictReader((tmp_path / "conflicts.csv").open(encoding="utf-8-sig")))
    assert any("MISSING-TARGET" in row["原因"] for row in conflicts)
    near = list(
        csv.DictReader((tmp_path / "near_duplicates.csv").open(encoding="utf-8-sig"))
    )
    assert {row["PN"] for row in near} == {"CLEANSE-DEC-E"}
    assert run.counts["s4_near_decision_create"] == 1
    assert run.counts["s4_near_decision_bind"] == 3
    assert run.counts["s4_near_duplicate"] == 1


def test_second_apply_into_new_out_dir_skips_known_near_duplicates(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(255294, "0302A6DE", status="merged", merged_into_id=7407)
    fake.add_part(7407, "0231A8K1")
    fake.add_part(
        8446, "HP惠普 331FLR 789897-001 629135-B21 629133-002", aliases=["789897-001"]
    )
    fake.near_duplicates["CLEANSE-NEAR-R2"] = [
        {"pn_std": "CLEANSE-NEAR-OLD", "description": "候选", "reason": "近似(匹配度 0.9)"}
    ]
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        real = make_pn(session, users["admin"], "789897-001")
        shell = make_pn(
            session, users["admin"], "HP惠普 331FLR 789897-001 629135-B21 629133-002", active=False
        )
        add_link(session, 3816, None, pn_std="789897-001", status="merged", merged_into=8446)
        add_link(session, 8446, real)
        add_link(session, 255294, None, pn_std="0302A6DE", status="merged", merged_into=7407)
        make_pn(session, users["admin"], "CLEANSE-NEAR-R2")
        shell_id = shell.id
    assert shell_id

    first = runner(database, settings, fake, tmp_path / "first", d2_pairs=())
    first.apply()
    assert first.write_count == 0
    assert fake.create_calls == 1
    assert all(ok for _, ok, _ in first.assertions), first.assertions

    second = runner(database, settings, fake, tmp_path / "second", d2_pairs=())
    second.apply()
    assert second.write_count == 0
    assert fake.create_calls == 1  # 没有第二次 POST /parts
    assert all(ok for _, ok, _ in second.assertions), second.assertions
    journal = [
        json.loads(line)
        for line in (tmp_path / "second" / "journal.jsonl").read_text().splitlines()
    ]
    assert not [record for record in journal if record["write"]]
    assert any(
        record["action"] == "create_part"
        and isinstance(record["result"], dict)
        and record["result"].get("status") == "skip_known_near_duplicate"
        for record in journal
    )


def test_s5_unlocked_same_value_is_written(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(5419, "CLEANSE-S5S", fields={"brand": "同值"}, locked_fields=[])
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-S5S", manual={"brand": "同值"})
        add_link(session, 5419, pn)
        pn_id = pn.id

    run = runner(database, settings, fake, tmp_path)
    run._run_s5({})

    patches = [
        body for request, body in zip(fake.write_requests, fake.request_bodies)
        if request.method == "PATCH"
    ]
    assert len(patches) == 1 and patches[0]["brand"] == "同值"
    with database.sessions() as session:
        assert not session.get(PN, pn_id).manual_catalog
    assert run.counts["s5_locked_fields_missing"] == 0


def test_force_create_overrides_known_near_duplicate(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.near_duplicates["CLEANSE-FORCE-KNOWN"] = [
        {"pn_std": "NEAR-OLD", "description": "旧候选", "reason": "近似"}
    ]
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-FORCE-KNOWN")
        pn_id = pn.id

    run = runner(
        database,
        settings,
        fake,
        tmp_path,
        force_create={"CLEANSE-FORCE-KNOWN"},
    )
    run.known_near_duplicates = {
        str(pn_id): [{"pn_std": "NEAR-OLD", "description": "旧候选", "reason": "近似"}]
    }
    run._run_s4()

    assert fake.create_calls == 2
    assert fake.request_bodies[-1]["force"] is True
    with database.sessions() as session:
        assert (
            session.scalar(select(CatalogPartLink).where(CatalogPartLink.pn_id == pn_id))
            is not None
        )


def test_decision_label_tolerates_spaces():
    from app.services.pn_master_cleanse import _normalize_decision_label

    assert _normalize_decision_label("候选 1") == "候选1"
    assert _normalize_decision_label("候选2") == "候选2"
    assert _normalize_decision_label(" 新建 ") == "新建"
    assert _normalize_decision_label("DELL R730 整机") == "DELL R730 整机"


def test_alias_ensure_backfills_missing_and_is_idempotent(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7301, "ITS-PN-7301")
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-ALIAS-7301")
        add_link(session, 7301, pn, pn_std="ITS-PN-7301")

    run = runner(database, settings, fake, tmp_path)
    before = len(fake.write_requests)
    run._run_alias_ensure()
    assert len(fake.write_requests) == before + 1
    assert any(
        alias["pn_raw"] == "CLEANSE-ALIAS-7301" and alias["part_id"] == 7301
        for alias in fake.aliases.values()
    )
    run._run_alias_ensure()
    assert len(fake.write_requests) == before + 1  # 第二次零请求
    assert run.counts["S4.5_alias_create"] == 1
    assert run.counts["S4.5_alias_exists"] == 1


def test_alias_ensure_existing_is_zero_request(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7302, "ITS-PN-7302", aliases=["CLEANSE-ALIAS-7302"])
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-ALIAS-7302")
        add_link(session, 7302, pn, pn_std="ITS-PN-7302")

    run = runner(database, settings, fake, tmp_path)
    run._run_alias_ensure()
    assert not fake.write_requests
    assert run.counts["S4.5_alias_exists"] == 1


def test_alias_ensure_other_part_conflicts_and_writes_csv(
    postgres_database, users, postgres_settings, tmp_path
):
    database = postgres_database
    fake = FakeItsp()
    fake.add_part(7303, "ITS-PN-7303")
    fake.add_part(7304, "OTHER-PN-7304", aliases=["CLEANSE-ALIAS-CONFLICT"])
    settings = make_settings(postgres_settings)
    with database.sessions.begin() as session:
        pn = make_pn(session, users["admin"], "CLEANSE-ALIAS-CONFLICT")
        add_link(session, 7303, pn, pn_std="ITS-PN-7303")

    run = runner(database, settings, fake, tmp_path)
    run._run_alias_ensure()
    run._write_manifests()
    # 另一种 part 的别名在目标详情里看不到，只能靠 POST 的 409 发现；不应写成新别名。
    assert not any(
        alias["pn_raw"] == "CLEANSE-ALIAS-CONFLICT" and alias["part_id"] == 7303
        for alias in fake.aliases.values()
    )
    conflicts = list(csv.DictReader((tmp_path / "conflicts.csv").open(encoding="utf-8-sig")))
    assert any(row["part_id"] == "7303" for row in conflicts)
    assert run.counts["S4.5_alias_conflict"] == 1
