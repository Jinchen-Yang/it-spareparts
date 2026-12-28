"""it-spareparts 的两个专用只读 POST 查询；无数据库连接、无任何上游写接口。"""

import argparse
import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from pydantic import AnyHttpUrl
from sqlalchemy import ColumnElement, case, func, literal, or_, select

from app.catalog_import_models import CatalogPartLink
from app.config import Settings, get_settings, validate_price_reference_endpoint
from app.db import Database
from app.models import PN, now_utc
from app.services.catalog import refresh_catalog
from app.services.catalog_mirror import (
    NAMESPACE,
    lock_mirror,
    older_than_mirror,
    parse_source_version,
    source_baseline,
)
from app.services.description_parser import parse_description
from app.services.pn import normalize_pn

_LIMIT = 4 * 1024 * 1024
# 契约 §4：500 条全中文 4000 字描述约 6 MB，消费者响应上限不低于 8 MiB。
_LIST_LIMIT = 8 * 1024 * 1024
_BY_IDS_DEADLINE_SECONDS = 8.0
_LIST_DEADLINE_SECONDS = 8.0


class CatalogUnavailable(Exception):
    pass


class ItspCatalog:
    def __init__(self, url: str, token: str, *, transport=None, list_max_bytes=_LIST_LIMIT):
        self.url = str(validate_price_reference_endpoint(AnyHttpUrl(url))).rstrip("/")
        self.token, self.transport = token, transport
        self.list_max_bytes = list_max_bytes

    def _query(self, endpoint: str, body: dict) -> list[dict]:
        if endpoint not in {"resolve", "snapshots"}:
            raise ValueError("只能调用商品主数据只读查询")
        try:
            with httpx.Client(
                transport=self.transport, timeout=15, follow_redirects=False
            ) as client:
                with client.stream(
                    "POST",
                    f"{self.url}/{endpoint}",
                    json=body,
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        raise ValueError
                    chunks = bytearray()
                    for chunk in response.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > _LIMIT:
                            raise ValueError
            import json

            data = json.loads(chunks)
            if (
                data.get("schemaVersion") != 1
                or not isinstance(data.get("items"), list)
                or len(data["items"]) > 100
            ):
                raise ValueError
            if not all(isinstance(item, dict) for item in data["items"]):
                raise ValueError
            return data["items"]
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise CatalogUnavailable("上游商品只读查询暂不可用") from None

    async def _current_parts(self, part_ids: list[int]) -> list[dict]:
        # httpx 的 read timeout 按单次读重置；外层总预算保证持续慢流也会取消。
        # 独立于旧 resolve/snapshots，给投递方 15s 总预算留出本地事务时间。
        async with asyncio.timeout(_BY_IDS_DEADLINE_SECONDS):
            async with httpx.AsyncClient(
                transport=self.transport, timeout=_BY_IDS_DEADLINE_SECONDS, follow_redirects=False
            ) as client:
                async with client.stream(
                    "POST",
                    f"{self.url}/by-ids",
                    json={"partIds": part_ids},
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        raise ValueError
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > _LIMIT:
                            raise ValueError
            data = json.loads(chunks)
            if (
                type(data.get("schemaVersion")) is not int
                or data.get("schemaVersion") != 1
                or not isinstance(data.get("items"), list)
                or len(data["items"]) > len(part_ids)
                or not all(isinstance(item, dict) for item in data["items"])
            ):
                raise ValueError
            return data["items"]

    def parts_by_ids(self, part_ids: list[int]) -> list[dict]:
        """按原身份读取当前 /list 同形快照；墓碑不得重定向为目标 part。"""
        if (
            not 1 <= len(part_ids) <= 100
            or any(type(part) is not int or not 1 <= part <= 2**63 - 1 for part in part_ids)
            or len(set(part_ids)) != len(part_ids)
        ):
            raise ValueError("每批需 1 至 100 个不同的正整数身份")
        try:
            # 调用点均为同步 worker/服务线程；总预算覆盖建连、等待与整段响应读取。
            items = asyncio.run(self._current_parts(part_ids))
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise CatalogUnavailable("上游目录当前快照暂不可用") from None
        identities = [item.get("partId") for item in items]
        if (
            any(type(part) is not int for part in identities)
            or len(identities) != len(part_ids)
            or set(identities) != set(part_ids)
        ):
            # 缺失身份不能视作成功，也不创建带猜测内容的空壳。
            raise CatalogUnavailable("上游目录身份缺失或不匹配")
        return items

    def list_parts(self, cursor: str | None, limit: int, *, timeout_seconds=None) -> dict:
        """POST /list 整目录列举（resale v1 契约）；只读，返回完整分页信封。"""
        if not 1 <= limit <= 500:
            raise ValueError("目录页大小必须为 1 至 500")
        try:
            timeout = min(_LIST_DEADLINE_SECONDS, timeout_seconds or _LIST_DEADLINE_SECONDS)
            return asyncio.run(self._list_page(cursor, limit, timeout))
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise CatalogUnavailable("上游整目录列举暂不可用") from None

    async def _list_page(self, cursor, limit, timeout):
        body = {"limit": limit}
        if cursor is not None:
            body["cursor"] = cursor
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(
                transport=self.transport, timeout=timeout, follow_redirects=False
            ) as client:
                async with client.stream(
                    "POST",
                    f"{self.url}/list",
                    json=body,
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        raise ValueError
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > self.list_max_bytes:
                            raise ValueError
            data = json.loads(chunks)
            # 信封基础形状；分页语义（非空页必带 nextCursor 等）由导入侧校验。
            next_cursor = data.get("nextCursor")
            if (
                data.get("schemaVersion") != 1
                or not isinstance(data.get("items"), list)
                or len(data["items"]) > limit
                or type(data.get("hasMore")) is not bool
                or not (
                    next_cursor is None
                    or (isinstance(next_cursor, str) and 0 < len(next_cursor) <= 512)
                )
            ):
                raise ValueError
            if not all(isinstance(item, dict) for item in data["items"]):
                raise ValueError
            return data

    def fetch(self, items: dict[str, str]) -> dict[str, dict]:
        try:
            return self._fetch(items)
        except (TypeError, ValueError, AttributeError, KeyError):
            raise CatalogUnavailable("上游商品只读查询返回格式无效") from None

    def _fetch(self, items: dict[str, str]) -> dict[str, dict]:
        if not items or len(items) > 100:
            raise ValueError("每批只读查询需要 1 至 100 个 PN")
        resolved = self._query(
            "resolve", {"items": [{"sourceKey": key, "pnRaw": pn} for key, pn in items.items()]}
        )
        by_key = {item.get("sourceKey"): item for item in resolved}
        if len(by_key) != len(items) or set(by_key) != set(items):
            raise CatalogUnavailable("上游商品只读查询返回项目不完整")
        accepted, results = {}, {}
        for key, item in by_key.items():
            status = item.get("status")
            if status == "exact" and normalize_pn(item.get("pnStd")) != normalize_pn(items[key]):
                status = "mismatch"
            part_id = item.get("partId")
            if status == "exact" and (type(part_id) is not int or part_id < 1):
                raise CatalogUnavailable("上游商品只读查询返回身份无效")
            results[key] = {
                "status": status
                if status in {"exact", "alias", "merged", "ambiguous", "not_found", "mismatch"}
                else "ambiguous",
                "fields": {},
                "sales_record_count": None,
                "sales_record_count_as_of": None,
            }
            if status == "exact":
                accepted[key] = part_id
        if accepted:
            raw = self._query("snapshots", {"partIds": sorted(set(accepted.values()))})
            if any(type(item.get("requestedPartId")) is not int for item in raw):
                raise CatalogUnavailable("上游商品快照返回身份无效")
            snapshots = {item.get("requestedPartId"): item for item in raw}
            if (
                len(raw) != len(snapshots)
                or len(snapshots) != len(set(accepted.values()))
                or set(snapshots) != set(accepted.values())
            ):
                raise CatalogUnavailable("上游商品快照返回项目不完整")
            for key, part_id in accepted.items():
                snapshot = snapshots[part_id]
                if (
                    type(snapshot.get("partId")) is not int
                    or snapshot.get("partId") != part_id
                    or normalize_pn(snapshot.get("pnStd")) != normalize_pn(items[key])
                ):
                    results[key]["status"] = "mismatch"
                elif snapshot.get("status") != "active":
                    # D-36：isExcluded 不再把商品判为 inactive；治理标志照常投影字段。
                    results[key]["status"] = "inactive"
                else:
                    results[key] = map_snapshot(snapshot)
        checked = now_utc().isoformat()
        return {
            key: {**value, "checked_at": checked, "attempted_at": checked}
            for key, value in results.items()
        }


# itsp 参数英文键 → shop 中文键。speed 在内存品类下写作“速度等级”，其余写作“速率”；
# 反向写穿时需要两个中文键都能回到同一个 itsp 键。
SPEC_NAMES = {
    "capacity": "容量",
    "interface": "接口",
    "form_factor": "尺寸",
    "rpm": "转速",
    "generation": "内存代际",
    "frequency": "频率",
    "rank": "Rank",
    "cache": "缓存",
    "cache_size": "缓存",
    "l3_cache": "三级缓存",
    "cores": "核数",
    "cpu_cores": "核数",
    "core_count": "核数",
    "number_of_cores": "核数",
    "核心数": "核数",
    "threads": "线程数",
    "thread_count": "线程数",
    "number_of_threads": "线程数",
    "socket": "插槽",
    "cpu_socket": "插槽",
    "socket_type": "插槽",
    "base_frequency": "主频",
    "base_clock": "主频",
    "turbo_frequency": "睿频",
    "boost_clock": "睿频",
    "part_type": "部件类型",
    "speed": "速率",
}


# shop 资料字段 → itsp PartDetail fields 键；主数据接口新增 summary 后同名共享。
# 旧 /snapshots 没有 summary 时，snapshot_fields 仍回退到 description。
SHOP_FIELD_TO_ITSP = {
    "brand": "brand",
    "manufacturer": "manufacturer",
    "category_major": "category_major",
    "category_minor": "category_minor",
    "summary": "summary",
}

# 写 itsp 手工参数时单位必须与 itsp spec_extract.SPEC_KEYS 完全一致（契约 §写接口）；
# 中文键先经 itsp_spec_key 映射，再补齐规范单位。空值表示该键无单位。
ITSP_SPEC_UNITS = {
    "part_type": None,
    "capacity": "GB",
    "interface": None,
    "speed": "Gbps",
    "rpm": "RPM",
    "cache": "MB",
    "form_factor": None,
    "generation": None,
    "frequency": "MHz",
    "rank": None,
}


def _normalize_spec_key(key: str) -> str:
    return re.sub(r"[\s_-]+", "", key).lower()


# 同一中文键有多个英文别名时取声明顺序中的第一个，保证写穿结果确定。
_SPEC_KEY_BY_NAME: dict[str, str] = {}
_SPEC_KEY_BY_NORMALIZED_NAME: dict[str, str] = {}
_ENGLISH_SPEC_KEY_BY_NORMALIZED: dict[str, str] = {}
for _english, _chinese in SPEC_NAMES.items():
    _SPEC_KEY_BY_NAME.setdefault(_chinese, _english)
    _SPEC_KEY_BY_NORMALIZED_NAME.setdefault(_normalize_spec_key(_chinese), _english)
    _ENGLISH_SPEC_KEY_BY_NORMALIZED.setdefault(_normalize_spec_key(_english), _english)
# 内存品类的展示名与通用“速率”共用 itsp speed 键。
_SPEC_KEY_BY_NAME.setdefault("速度等级", "speed")
_SPEC_KEY_BY_NORMALIZED_NAME.setdefault(_normalize_spec_key("速度等级"), "speed")


def itsp_spec_key(shop_key: str) -> str | None:
    """shop 中文参数键反查 itsp 英文键；未知键返回 None，保留为本地人工值。"""
    if not isinstance(shop_key, str) or not shop_key.strip():
        return None
    key = shop_key.strip()
    if key in _SPEC_KEY_BY_NAME:
        return _SPEC_KEY_BY_NAME[key]
    normalized = _normalize_spec_key(key)
    if normalized in _SPEC_KEY_BY_NORMALIZED_NAME:
        return _SPEC_KEY_BY_NORMALIZED_NAME[normalized]
    # 人工直接输入合法英文键时沿用原键，不把已知键误判为无法映射。
    return _ENGLISH_SPEC_KEY_BY_NORMALIZED.get(normalized)


def snapshot_fields(snapshot: dict) -> tuple[dict, dict]:
    """把 /snapshots 与 /list 共用的 camelCase 商品字段转成本地资料候选。

    返回 (fields, spec_details)；与 map_snapshot 的字段语义完全一致，供
    两条消费路径复用，不做人工覆盖或来源冲突判断。
    """
    mapping = {
        "brand": "brand",
        "categoryMajor": "category_major",
        "categoryMinor": "category_minor",
    }
    fields = {}
    # M1：itsp 新 summary 列存量全空，不能把空值当成人工清空。非空 summary
    # 优先；为空/缺失时回退旧 description。两者都空时不产出 summary 键，
    # 由 _project_catalog 保留 shop 已有显示值。
    value = snapshot.get("summary")
    if not (isinstance(value, str) and value.strip()):
        value = snapshot.get("description")
    if isinstance(value, str) and value.strip():
        fields["summary"] = value.strip()[:20000]
    for source, target in mapping.items():
        value = snapshot.get(source)
        if isinstance(value, str) and value.strip():
            fields[target] = value.strip()[: 20000 if target == "summary" else 100]
    parsed = parse_description(fields.get("summary", ""))["fields"]
    # 主数据明确返回 manufacturer 时（包括 null/空）以它为准，清空不会被描述解析回填；
    # 旧快照没有该键时仍从商品描述补出未单列的制造商。
    if "manufacturer" in snapshot:
        value = snapshot.get("manufacturer")
        if isinstance(value, str) and value.strip():
            fields["manufacturer"] = value.strip()[:100]
    elif parsed.get("manufacturer"):
        fields["manufacturer"] = parsed["manufacturer"]
    specs, details = {}, {}
    spec_names = dict(SPEC_NAMES)
    if parsed.get("category_major") == "内存" or "内存" in str(
        fields.get("category_major", "")
    ) + str(fields.get("category_minor", "")):
        spec_names["speed"] = "速度等级"
    # 仅归一已知参数名的书写差异；未知键及原始 key/value/unit 保持可追溯。
    spec_names = {_normalize_spec_key(key): value for key, value in spec_names.items()}
    specs_source = snapshot.get("specs")
    for item in (specs_source if isinstance(specs_source, list) else [])[:100]:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            continue
        raw_key = item["key"].strip()[:100]
        key = spec_names.get(re.sub(r"[\s_-]+", "", raw_key).lower(), raw_key)
        value = item.get("value")
        if not key or value is None or str(value).strip() == "":
            continue
        unit = str(item.get("unit") or "")[:100]
        value = str(value).strip()[:2000]
        specs[key] = f"{value} {unit}".strip() if unit and not value.endswith(unit) else value
        details[key] = {
            "raw_key": raw_key,
            "raw_value": value,
            "unit": unit,
            "upstream_source": str(item.get("source") or "")[:100],
        }
    if specs:
        fields["specs"] = specs
    return fields, details


def map_snapshot(snapshot: dict) -> dict:
    # 只消费主数据库给出的历史销售行聚合；不从价格记录或数量推断。
    count = snapshot.get("salesRecordCount")
    if type(count) is not int or count < 0:
        count = None
    as_of = snapshot.get("salesRecordCountAsOf")
    if as_of is None:
        # 有值计数必须带可信的UTC聚合时点；旧版缺字段不代表零销售。
        count = None
    else:
        try:
            stamp = datetime.fromisoformat(as_of)
            if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
                raise ValueError
            as_of = stamp.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except (TypeError, ValueError, OverflowError):
            # 提供了无效时间的聚合不能作为可信排序依据；不影响其他商品字段。
            count, as_of = None, None
    fields, details = snapshot_fields(snapshot)
    return {
        "status": "exact",
        "part_id": snapshot["partId"],
        "pn": snapshot["pnStd"],
        "upstream_updated_at": snapshot.get("updatedAt"),
        "needs_review": bool(snapshot.get("needsReview")),
        "sales_record_count": count,
        "sales_record_count_as_of": as_of,
        "sales_record_count_part_id": snapshot["partId"],
        "sales_record_count_pn_norm": normalize_pn(snapshot["pnStd"]),
        "fields": fields,
        "spec_details": details,
        # M1：保留 itsp 两个原值；shop summary 的投影规则在 snapshot_fields 中。
        "pn_master_fields": {
            "summary": snapshot.get("summary"),
            "description": snapshot.get("description"),
        },
    }


def _due_condition(hours: int, now) -> ColumnElement:
    """到期筛选推到 SQL 侧执行：到期（或快照时间不可解析）才进候选批。

    attempted_at/checked_at 都由本服务以 UTC isoformat 写入，同形字符串按
    字典序比较等价于时间比较；格式不完整的旧值视为到期，与原 Python 侧
    逐行 _due 的语义一致。
    """
    snapshot = PN.itsp_snapshot
    attempted = func.coalesce(snapshot.op("->>")("attempted_at"), snapshot.op("->>")("checked_at"))
    parseable = attempted.op("~")(literal(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"))
    # 上轮失败的按 1 小时退避重试，其余按刷新周期到期。
    failed = func.coalesce(snapshot.op("->>")("error"), "") != ""
    cutoff = case(
        (failed, literal((now - timedelta(hours=1)).isoformat())),
        else_=literal((now - timedelta(hours=hours)).isoformat()),
    )
    # 时间不可解析视为到期；可解析则按退避/到期阈值比较（case 避免对
    # JSONB 运算结果取反，SQLAlchemy 对该类型没有注册 inv 运算符）。
    return or_(
        attempted.is_(None),
        case((parseable, attempted <= cutoff), else_=literal(True)),
    )


def sync_catalog(
    sessions, settings: Settings, *, pn_ids=None, force=False, limit=100, provider=None
) -> dict:
    """网络查询在事务外；更新时锁 PN 并重新投影，人工并发修改不会被覆盖。"""
    if provider is None and (
        not settings.itsp_catalog_url or not settings.itsp_catalog_token.get_secret_value()
    ):
        return {"status": "unconfigured", "checked": 0, "exact": 0}
    now = now_utc()
    with sessions() as session:
        # 到期筛选仍在 SQL；最多 100 行额外记录源身份/版本，供锁后复核。
        query = (
            select(
                PN.id,
                PN.pn_display,
                PN.itsp_snapshot["status"].label("source_status"),
                PN.itsp_snapshot["part_id"].label("source_part_id"),
                PN.itsp_snapshot["upstream_updated_at"].label("source_version"),
                PN.itsp_snapshot["pn_master_version"].label("master_version"),
                CatalogPartLink.part_id.label("linked_part_id"),
                CatalogPartLink.status.label("linked_status"),
                CatalogPartLink.upstream_updated_at.label("linked_version"),
            )
            .outerjoin(
                CatalogPartLink,
                (CatalogPartLink.source_namespace == NAMESPACE) & (CatalogPartLink.pn_id == PN.id),
            )
            .where(PN.catalog_active.is_(True), PN.merged_into_id.is_(None))
            .order_by(PN.created_at, PN.id)
        )
        if pn_ids is not None:
            query = query.where(PN.id.in_(pn_ids))
        if not force:
            query = query.where(_due_condition(settings.itsp_catalog_refresh_hours, now))
        candidates = session.execute(query.limit(min(limit, 100))).all()
    if not candidates:
        return {"status": "current", "checked": 0, "exact": 0}
    provider = provider or ItspCatalog(
        str(settings.itsp_catalog_url), settings.itsp_catalog_token.get_secret_value()
    )
    error = None
    try:
        snapshots = provider.fetch({str(row.id): row.pn_display for row in candidates})
    except CatalogUnavailable as failure:
        error, snapshots = str(failure), {}
    exact = 0
    for row in candidates:
        with sessions.begin() as session:
            lock_mirror(session)
            pn = session.scalar(select(PN).where(PN.id == row.id).with_for_update())
            if (
                pn is None
                or not pn.catalog_active
                or pn.merged_into_id is not None
                or pn.pn_display != row.pn_display
            ):
                continue
            old = pn.itsp_snapshot or {}
            incoming = snapshots.get(str(row.id), {})
            link = session.scalar(
                select(CatalogPartLink)
                .where(
                    CatalogPartLink.source_namespace == NAMESPACE,
                    CatalogPartLink.pn_id == pn.id,
                )
                .with_for_update()
            )
            if not error and incoming.get("status") == "exact":
                part_id = incoming.get("part_id")
                if link is not None and (link.part_id != part_id or link.status != "active"):
                    continue
                if older_than_mirror(
                    part_id,
                    parse_source_version(incoming.get("upstream_updated_at")),
                    link=link,
                    snapshots=(old,),
                ):
                    continue
            # 未找到/失败没有源版本；身份切换也不能比较两个不同 part 的时间。
            # 必须先证明取数期间当前镜像未变，不能借本机时间覆盖新通知。
            unversioned_or_changed_identity = (
                error
                or incoming.get("status") != "exact"
                or incoming.get("part_id") != old.get("part_id")
            )
            snapshot_changed = source_baseline(old) != (
                row.source_status,
                row.source_part_id,
                row.source_version,
                row.master_version,
            )
            current_link = (
                (link.part_id, link.status, link.upstream_updated_at)
                if link
                else (None, None, None)
            )
            link_changed = current_link != (
                row.linked_part_id,
                row.linked_status,
                row.linked_version,
            )
            if unversioned_or_changed_identity and (snapshot_changed or link_changed):
                continue
            # 较早发起的慢请求不能覆盖更新一轮同步已经提交的快照。
            previous_start = (pn.itsp_snapshot or {}).get("fetch_started_at")
            try:
                if previous_start and datetime.fromisoformat(previous_start) > now:
                    continue
            except (ValueError, TypeError):
                pass
            if error:
                pn.itsp_snapshot = {
                    **pn.itsp_snapshot,
                    # resolve 后 snapshots 失败时身份可能已变化。旧商品资料继续
                    # 可读，但无法证明归属的销售聚合必须清空，不能沿用或猜零。
                    "sales_record_count": None,
                    "sales_record_count_as_of": None,
                    "error": error,
                    "attempted_at": now.isoformat(),
                    "fetch_started_at": now.isoformat(),
                }
            else:
                snapshot = {**snapshots[str(row.id)], "fetch_started_at": now.isoformat()}
                if snapshot.get("status") == "exact":
                    # 每日 /snapshots 刷新不能丢掉写穿所需的乐观并发基线；
                    # 只在开关打开时补写新键，关闭时仅保留已有键，避免改变旧行为。
                    version = (
                        snapshot.get("upstream_updated_at")
                        if settings.pn_master_write_through
                        else None
                    )
                    if (not isinstance(version, str) or not version) and old.get(
                        "part_id"
                    ) == snapshot.get("part_id"):
                        version = old.get("pn_master_version")
                    if isinstance(version, str) and version:
                        snapshot["pn_master_version"] = version
                pn.itsp_snapshot = snapshot
                exact += pn.itsp_snapshot["status"] == "exact"
                refresh_catalog(session, pn)
    return {"status": "unavailable" if error else "ok", "checked": len(candidates), "exact": exact}


def main():
    parser = argparse.ArgumentParser(description="同步只读商品主数据到本地快照")
    parser.add_argument("--pn-id", action="append", type=UUID)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    settings = get_settings()
    database = Database(settings)
    try:
        if args.all:
            with database.sessions() as session:
                ids = list(
                    session.scalars(
                        select(PN.id)
                        .where(PN.catalog_active.is_(True), PN.merged_into_id.is_(None))
                        .order_by(PN.id)
                    )
                )
            for start in range(0, len(ids), 100):
                print(
                    sync_catalog(
                        database.sessions,
                        settings,
                        pn_ids=ids[start : start + 100],
                        force=args.force,
                    )
                )
        else:
            print(
                sync_catalog(
                    database.sessions,
                    settings,
                    pn_ids=args.pn_id,
                    force=args.force,
                    limit=args.limit,
                )
            )
    finally:
        database.dispose()


if __name__ == "__main__":
    main()


def sync_due_catalog(sessions, settings) -> bool:
    """普通 worker 独立调度；不依赖图片云、模型或 AI_PAUSED。"""
    result = sync_catalog(sessions, settings)
    return bool(result.get("checked"))
