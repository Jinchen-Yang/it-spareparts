"""it-spareparts PN 主数据集成客户端；只依赖 .task/itsp-pn-master-api.md 契约。

读接口不要求幂等键；写请求由客户端生成 X-Request-Id，网络失败时用同一个
ID 重试（itsp 按 request_id 重放首次结果）。本模块不连接数据库、不推断业务。
"""

import json
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from pydantic import AnyHttpUrl

from app.config import Settings
from app.services.itsp_catalog import (
    ITSP_SPEC_UNITS,
    SHOP_FIELD_TO_ITSP,
    itsp_spec_key,
    map_snapshot,
    snapshot_fields,
)

# 200 条全字段详情可能接近 8 MiB；与目录列举使用同一量级上限。
_LIMIT = 8 * 1024 * 1024
_TIMEOUT = 15
_WRITE_RETRIES = 2
_ACTOR_SYSTEM = "shop"
_PATH_MARKER = "/api/integrations/"


class PnMasterUnavailable(Exception):
    """主数据服务不可用、未配置或返回格式无效；调用方不得只改本地。"""


class PnMasterNotConfigured(PnMasterUnavailable):
    """开关打开但地址或服务密钥缺失。"""


class PnMasterBadRequest(PnMasterUnavailable):
    """请求头/游标/参数被上游拒绝；调用方可以换一种已保存的游标再试。"""


class PnMasterRejected(PnMasterBadRequest):
    """上游返回明确的业务冲突/不存在（409/404 等），带契约里的 detail。

    ``code``/``detail`` 供调用方区分 pn_exists、near_duplicate、alias_exists；
    既有的 ``except PnMasterBadRequest`` / ``PnMasterUnavailable`` 行为不变。
    """

    def __init__(self, status: int, detail: dict):
        message = (
            detail.get("message") if isinstance(detail.get("message"), str) else ""
        ) or f"主数据请求被拒绝({status})"
        super().__init__(message)
        self.status = status
        self.detail = detail
        self.code = detail.get("code") if isinstance(detail.get("code"), str) else None


class _Transient(PnMasterUnavailable):
    """网络/传输失败；只有这类错误可以用同一幂等键重试。"""


class PnMasterConflict(PnMasterUnavailable):
    """itsp 乐观并发冲突；本地必须零改动。"""

    def __init__(self, current_version: str | None = None):
        super().__init__("主数据已被他人修改，请刷新后重试")
        self.current_version = current_version


def pn_master_base_url(catalog_url: AnyHttpUrl | str) -> str:
    """从既有 ITSP_CATALOG_URL 推导同源主数据前缀。

    既有配置是 ``…/api/integrations/resale/parts`` 形式的专用接口根地址；
    主数据接口是同一服务下的 ``/api/integrations/pn-master``。保留反向代理
    可能使用的前缀，只替换 ``/api/integrations/`` 之后的部分。
    """
    value = str(catalog_url).rstrip("/")
    index = value.find(_PATH_MARKER)
    if index >= 0:
        prefix = value[:index]
    else:
        parsed = urlsplit(value)
        prefix = f"{parsed.scheme}://{parsed.netloc}"
    return f"{prefix}/api/integrations/pn-master"


def build_pn_master_client(settings: Settings) -> "ItsPpPnMaster":
    token = settings.itsp_pn_master_token.get_secret_value().strip()
    if not token:
        raise PnMasterNotConfigured("主数据写入未配置")
    if settings.itsp_base_url:
        # 显式地址优先：允许本地 http 演练，生产仍可用 ITSP_CATALOG_URL 同源推导。
        url = f"{str(settings.itsp_base_url).rstrip('/')}/api/integrations/pn-master"
    elif settings.itsp_catalog_url:
        url = pn_master_base_url(settings.itsp_catalog_url)
    else:
        raise PnMasterNotConfigured("主数据写入未配置")
    return ItsPpPnMaster(url, token)


class ItsPpPnMaster:
    def __init__(self, url: str, token: str, *, transport=None, max_bytes=_LIMIT):
        self.url = url.rstrip("/")
        self.token = token
        self.transport = transport
        self.max_bytes = max_bytes

    def _headers(self, actor_user: str, *, request_id=None) -> dict[str, str]:
        if not isinstance(actor_user, str) or not 1 <= len(actor_user) <= 64:
            raise ValueError("X-Actor-User 必须为 1–64 个字符")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "X-Actor-System": _ACTOR_SYSTEM,
            "X-Actor-User": quote(actor_user, safe=""),
            "Accept-Encoding": "identity",
        }
        if request_id is not None:
            headers["X-Request-Id"] = str(request_id)
        return headers

    def _send(
        self,
        method: str,
        path: str,
        *,
        body=None,
        params=None,
        actor_user,
        request_id=None,
        timeout=_TIMEOUT,
    ):
        headers = self._headers(actor_user, request_id=request_id)
        try:
            with httpx.Client(
                transport=self.transport, timeout=timeout, follow_redirects=False
            ) as client:
                with client.stream(
                    method, f"{self.url}{path}", json=body, params=params, headers=headers
                ) as response:
                    if (
                        response.headers.get("content-encoding", "identity") != "identity"
                        or response.status_code not in {200, 201}
                    ):
                        status = response.status_code
                        detail = self._error_detail(response)
                        raise _HttpFailure(status, detail)
                    chunks = bytearray()
                    for chunk in response.iter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > self.max_bytes:
                            raise ValueError("主数据响应超过大小上限")
            data = json.loads(chunks)
        except _HttpFailure as failure:
            self._raise_for_status(failure)
        except httpx.HTTPError:
            raise _Transient("主数据服务暂不可用") from None
        except (ValueError, TypeError, AttributeError):
            raise PnMasterUnavailable("主数据服务返回格式无效") from None
        if not isinstance(data, dict):
            raise PnMasterUnavailable("主数据服务返回格式无效")
        return data

    @staticmethod
    def _error_detail(response: httpx.Response) -> dict:
        try:
            # 流式响应必须先 read() 才能读错误体；否则把 409 误报成协议错误。
            response.read()
            payload = response.json()
        except (ValueError, TypeError, AttributeError):
            return {}
        detail = payload.get("detail") if isinstance(payload, dict) else None
        return detail if isinstance(detail, dict) else {}

    @staticmethod
    def _raise_for_status(failure: "_HttpFailure"):
        if failure.status == 409 and failure.detail.get("code") == "version_conflict":
            current = failure.detail.get("current_version")
            raise PnMasterConflict(current if isinstance(current, str) else None) from None
        if failure.status in {400, 404, 409, 422}:
            raise PnMasterRejected(failure.status, failure.detail) from None
        raise PnMasterUnavailable("主数据服务暂不可用") from None

    def _read(self, method: str, path: str, *, body=None, params=None, actor_user):
        return self._send(method, path, body=body, params=params, actor_user=actor_user)

    def _write(
        self, method: str, path: str, *, body, actor_user, request_id=None, timeout=_TIMEOUT
    ):
        # 清洗任务传 uuid5 固定幂等键；普通写穿仍每次生成新 UUID。
        request_id = request_id or uuid4()
        for attempt in range(_WRITE_RETRIES + 1):
            try:
                return self._send(
                    method,
                    path,
                    body=body,
                    actor_user=actor_user,
                    request_id=request_id,
                    timeout=timeout,
                )
            except _Transient:
                # 只有网络/传输失败可安全重放；HTTP 409/503 等是明确响应，不重试。
                if attempt >= _WRITE_RETRIES:
                    raise
        raise PnMasterUnavailable("主数据服务暂不可用")

    def get_part(self, part_id: int, *, actor_user: str) -> dict:
        data = self._read("GET", f"/parts/{int(part_id)}", actor_user=actor_user)
        return self._detail(data)

    def batch_get(self, part_ids: list[int], *, actor_user: str) -> dict:
        if not 1 <= len(part_ids) <= 200:
            raise ValueError("每次 batch-get 需要 1 至 200 个 part_id")
        data = self._read(
            "POST",
            "/parts/batch-get",
            body={"part_ids": [int(item) for item in part_ids]},
            actor_user=actor_user,
        )
        items = data.get("items")
        missing = data.get("missing", [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise PnMasterUnavailable("主数据服务返回格式无效")
        if not isinstance(missing, list) or not all(type(item) is int for item in missing):
            raise PnMasterUnavailable("主数据服务返回格式无效")
        for item in items:
            self._validate_detail(item)
        return {"items": items, "missing": missing}

    def lookup(self, pn_raw: str, *, actor_user: str) -> dict:
        data = self._read(
            "POST", "/parts/lookup", body={"pn_raw": pn_raw}, actor_user=actor_user
        )
        if data.get("status") not in {
            "exact",
            "alias",
            "merged",
            "ambiguous",
            "not_found",
        }:
            raise PnMasterUnavailable("主数据服务返回格式无效")
        return data

    def changes(
        self,
        after: str | None = None,
        limit: int = 500,
        *,
        since: str | None = None,
        actor_user: str,
    ) -> dict:
        if after is not None and since is not None:
            raise ValueError("after 与 since 互斥")
        if not 1 <= limit <= 500:
            raise ValueError("changes 页大小必须为 1 至 500")
        params = {"limit": limit}
        if after is not None:
            params["after"] = after
        if since is not None:
            params["since"] = since
        data = self._read("GET", "/changes", params=params, actor_user=actor_user)
        items = data.get("items")
        if (
            not isinstance(items, list)
            or not all(isinstance(item, dict) for item in items)
            or type(data.get("has_more")) is not bool
            or not (
                data.get("next_cursor") is None
                or (
                    isinstance(data.get("next_cursor"), str)
                    and 0 < len(data["next_cursor"]) <= 512
                )
            )
        ):
            raise PnMasterUnavailable("主数据服务返回格式无效")
        return data

    def patch_part(
        self,
        part_id: int,
        *,
        baseline_version: str,
        fields: dict,
        actor_user: str,
        request_id=None,
    ) -> dict:
        body = {"baseline_version": baseline_version, **fields}
        data = self._write(
            "PATCH",
            f"/parts/{int(part_id)}",
            body=body,
            actor_user=actor_user,
            request_id=request_id,
        )
        self._validate_write(data, {"part_id", "version"})
        updated = data.get("updated")
        if not isinstance(updated, list) or not all(
            isinstance(item, str) for item in updated
        ):
            raise PnMasterUnavailable("主数据响应异常")
        return data

    def put_specs(
        self,
        part_id: int,
        *,
        baseline_version: str,
        specs: dict,
        actor_user: str,
        request_id=None,
    ) -> dict:
        body = {"baseline_version": baseline_version, "specs": specs}
        data = self._write(
            "PUT",
            f"/parts/{int(part_id)}/specs",
            body=body,
            actor_user=actor_user,
            request_id=request_id,
        )
        self._validate_write(data, {"part_id", "version", "specs"})
        if not isinstance(data.get("specs"), dict):
            raise PnMasterUnavailable("主数据服务返回格式无效")
        return data

    def create_part(
        self,
        *,
        pn_std: str,
        fields: dict,
        specs: dict,
        force: bool,
        actor_user: str,
        request_id=None,
    ) -> dict:
        body = {"pn_std": pn_std, **fields, "specs": specs, "force": force}
        data = self._write(
            "POST", "/parts", body=body, actor_user=actor_user, request_id=request_id
        )
        return data

    def merge_parts(
        self,
        *,
        source_part_id: int,
        target_part_id: int,
        reason: str,
        actor_user: str,
        request_id=None,
        timeout=_TIMEOUT,
    ) -> dict:
        return self._write(
            "POST",
            "/parts/merge",
            body={
                "source_part_id": int(source_part_id),
                "target_part_id": int(target_part_id),
                "reason": reason,
            },
            actor_user=actor_user,
            request_id=request_id,
            timeout=timeout,
        )

    def unmerge(self, *, merge_log_id: int, actor_user: str) -> dict:
        return self._write(
            "POST",
            "/parts/unmerge",
            body={"merge_log_id": int(merge_log_id)},
            actor_user=actor_user,
        )

    def rename_part(
        self,
        part_id: int,
        *,
        new_pn_std: str,
        reason: str,
        actor_user: str,
        request_id=None,
    ) -> dict:
        return self._write(
            "POST",
            f"/parts/{int(part_id)}/rename",
            body={"new_pn_std": new_pn_std, "reason": reason},
            actor_user=actor_user,
            request_id=request_id,
        )

    def create_alias(
        self, *, pn_raw: str, part_id: int, actor_user: str, request_id=None
    ) -> dict:
        return self._write(
            "POST",
            "/aliases",
            body={"pn_raw": pn_raw, "part_id": int(part_id)},
            actor_user=actor_user,
            request_id=request_id,
        )

    def delete_alias(self, alias_id: int, *, actor_user: str, request_id=None) -> dict:
        return self._write(
            "DELETE",
            f"/aliases/{int(alias_id)}",
            body=None,
            actor_user=actor_user,
            request_id=request_id,
        )

    @staticmethod
    def _validate_detail(detail: dict) -> None:
        if (
            type(detail.get("part_id")) is not int
            or detail["part_id"] < 1
            or not isinstance(detail.get("pn_std"), str)
            or not detail["pn_std"].strip()
            or detail.get("status") not in {"active", "merged"}
            or not isinstance(detail.get("version"), str)
            or not detail["version"]
            or not isinstance(detail.get("fields", {}), dict)
            or not isinstance(detail.get("specs", {}), dict)
        ):
            raise PnMasterUnavailable("主数据服务返回格式无效")

    def _detail(self, data: dict) -> dict:
        self._validate_detail(data)
        return data

    @staticmethod
    def _validate_write(data: dict, required: set[str]) -> None:
        if not required <= data.keys() or type(data.get("part_id")) is not int:
            raise PnMasterUnavailable("主数据服务返回格式无效")
        if not isinstance(data.get("version"), str) or not data["version"]:
            raise PnMasterUnavailable("主数据服务返回格式无效")


class _HttpFailure(Exception):
    def __init__(self, status: int, detail: dict):
        super().__init__(status)
        self.status = status
        self.detail = detail


def detail_as_snapshot(detail: dict) -> dict:
    """把 PartDetail 转成 map_snapshot 期望的 camelCase 快照形状。"""
    fields = detail.get("fields") or {}
    snapshot = {
        "partId": detail["part_id"],
        "pnStd": detail["pn_std"],
        "status": detail.get("status"),
        "updatedAt": detail.get("version"),
    }
    mapping = {
        "description": "description",
        "summary": "summary",
        "brand": "brand",
        "manufacturer": "manufacturer",
        "category_major": "categoryMajor",
        "category_minor": "categoryMinor",
    }
    for source, target in mapping.items():
        if source in fields:
            snapshot[target] = fields.get(source)
    specs = detail.get("specs") or {}
    snapshot["specs"] = [
        {
            "key": key,
            "value": item.get("value"),
            "unit": item.get("unit"),
            "source": item.get("source"),
        }
        for key, item in specs.items()
        if isinstance(item, dict)
    ]
    return snapshot


def map_detail(detail: dict) -> dict:
    """复用 map_snapshot 的字段/参数映射；失败统一按上游不可用处理。"""
    try:
        return map_snapshot(detail_as_snapshot(detail))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise PnMasterUnavailable("主数据服务返回格式无效") from None


def normalize_spec_units(specs: dict) -> dict:
    """给 itsp 参数 payload 补齐规范单位；None（删除该键）原样保留。

    写穿与清洗共用：itsp 的 validate_manual_specs 要求 unit 与 SPEC_KEYS 完全一致，
    仅按中文键映射成英文键还不够，容量/转速等必须带 GB/RPM 等单位。
    """
    normalized = {}
    for key, item in specs.items():
        if item is None:
            normalized[key] = None
        elif isinstance(item, dict):
            normalized[key] = {
                **item,
                "unit": ITSP_SPEC_UNITS.get(key, item.get("unit")),
            }
        else:
            normalized[key] = item
    return normalized


def build_write_payload(
    changes: dict, snapshot: dict | None = None
) -> tuple[dict, dict, list[str]]:
    """把 shop PATCH 变更拆成 itsp 字段、参数与无法映射的本地键。

    PUT /specs 是整组替换 manual specs，因此先带上快照里现有的 manual 参数，
    再叠加本次变更；只发变更差集会把其他人工参数误删。无法映射的键保留在
    shop 人工值，由 PATCH 响应列出，不能静默丢弃或改写成猜测的英文键。
    """
    fields, specs, unmapped = {}, {}, []
    for key, value in changes.items():
        if key == "specs":
            continue
        itsp_key = SHOP_FIELD_TO_ITSP.get(key)
        if itsp_key is None:
            continue
        fields[itsp_key] = None if value is None or value == "" else value
    if "specs" not in changes:
        return fields, specs, unmapped
    snapshot = snapshot or {}
    upstream = (snapshot.get("fields") or {}).get("specs") or {}
    details = snapshot.get("spec_details") or {}
    for name, value in upstream.items():
        detail = details.get(name) if isinstance(details, dict) else None
        if not isinstance(detail, dict) or detail.get("upstream_source") != "manual":
            continue
        itsp_key = itsp_spec_key(name)
        if itsp_key is None or value is None or str(value).strip() == "":
            continue
        specs[itsp_key] = {"value": str(value), "unit": None, "numeric_value": None}
    for name, item in (changes.get("specs") or {}).items():
        itsp_key = itsp_spec_key(name)
        if itsp_key is None or isinstance(item, (dict, list, tuple, set)):
            unmapped.append(name)
            continue
        specs[itsp_key] = (
            None
            if item is None or item == ""
            else {"value": str(item), "unit": None, "numeric_value": None}
        )
    return fields, normalize_spec_units(specs), unmapped


def applied_field_keys(response: dict, sent: dict) -> list[str]:
    """只认响应 updated（字段名列表，参数项形如 specs.<key>）。

    locked_fields 表示“人工改过、重导不覆盖”，不是拒绝写入；不能据此推断
    写入结果。响应缺 updated 属协议错误，调用方按 503 处理且本地零改动。
    """
    updated = response.get("updated")
    if not isinstance(updated, list) or not all(isinstance(item, str) for item in updated):
        raise PnMasterUnavailable("主数据响应异常")
    return [key for key in sent if key in updated]


def apply_write_to_snapshot(
    snapshot: dict,
    *,
    fields: dict,
    written_field_keys: list[str],
    changed_spec_names: list[str] | None,
    specs_response: dict | None,
    version: str,
    checked_at: str,
    part_id: int | None = None,
    pn_std: str | None = None,
) -> dict:
    """用写穿结果更新本地快照，保持 _project_catalog 读取的 fields/spec_details 结构。"""
    updated = dict(snapshot or {})
    local_fields = dict(updated.get("fields") or {})
    previous_summary = local_fields.get("summary")
    written = set(written_field_keys)
    for shop_key, itsp_key in SHOP_FIELD_TO_ITSP.items():
        if itsp_key not in written:
            continue
        value = fields.get(itsp_key)
        local_fields[shop_key] = value if value is not None else ""
    if changed_spec_names is not None and specs_response is not None:
        raw_specs = specs_response.get("specs") or {}
        spec_list = [
            {
                "key": key,
                "value": item.get("value"),
                "unit": item.get("unit"),
                "source": item.get("source"),
            }
            for key, item in raw_specs.items()
            if isinstance(item, dict)
        ]
        converted, converted_details = snapshot_fields({"specs": spec_list})
        local_specs = dict(local_fields.get("specs") or {})
        details = dict(updated.get("spec_details") or {})
        for shop_key in changed_spec_names:
            local_specs.pop(shop_key, None)
            details.pop(shop_key, None)
        local_specs.update(converted.get("specs") or {})
        details.update(converted_details)
        local_fields["specs"] = local_specs
        updated["spec_details"] = details
    updated["fields"] = local_fields
    # M1：写穿成功后快照保留 summary/description 两个原值。只改 summary 时
    # description 原值继续保留；旧快照没有 raw 区时用当前投影值兼容起步。
    raw_fields = dict(updated.get("pn_master_fields") or {})
    raw_fields.setdefault("summary", previous_summary)
    raw_fields.setdefault("description", previous_summary)
    if "summary" in written:
        raw_fields["summary"] = fields.get("summary")
    updated["pn_master_fields"] = raw_fields
    if part_id is not None:
        updated["part_id"] = part_id
    if pn_std:
        updated["pn"] = pn_std
    updated["status"] = "exact"
    updated["upstream_updated_at"] = version
    updated["pn_master_version"] = version
    updated["checked_at"] = checked_at
    updated.pop("error", None)
    return updated
