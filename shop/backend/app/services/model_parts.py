"""机型归属由 itsp 提供。库存只认有效身份映射与商城好坏 SKU。"""

import asyncio
import hashlib
import hmac
import re
import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, any_, bindparam, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.catalog_import_models import CatalogPartLink
from app.config import Settings
from app.models import PN, SKU

CATALOG_MAX_BYTES = 16 * 1024 * 1024
HTTP_TIMEOUT = 5.0
MAX_STOCK_BATCH = 1000


def _bigint_text(value: str) -> str:
    if int(value) > 2**63 - 1:
        raise ValueError("备件身份超出范围")
    return value


PartId = Annotated[
    str, Field(pattern=r"^[1-9][0-9]{0,18}$", max_length=19), AfterValidator(_bigint_text)
]
Identity = Annotated[str, Field(min_length=1, max_length=256)]
Quantity = Annotated[int, Field(ge=0, le=2**31 - 1)]


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Machine(DTO):
    id: Identity
    name: str
    brand: str
    aliases: list[str]


class Part(DTO):
    id: PartId
    pn: str
    name: str
    aliases: list[str]
    category: str
    specs: list[str]
    good: Quantity | None
    bad: Quantity | None


class MemberKey(DTO):
    modelId: Identity
    partId: PartId
    membershipVersion: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", max_length=64)]


class Member(MemberKey):
    position: str
    condition: str
    source: str
    rawPns: list[str] = Field(default_factory=list)


class Evidence(DTO):
    rawPns: list[str]
    position: str
    condition: str
    source: str
    status: Literal["confirmed", "needs_review"]


class EvidenceMember(MemberKey):
    evidence: Annotated[list[Evidence], Field(min_length=1)]


class ManagedMember(EvidenceMember):
    quantity: Annotated[int, Field(ge=1, le=2**31 - 1)] | None
    note: str


class Pending(DTO):
    id: Identity
    modelId: Identity
    rawPn: str
    position: str
    condition: str
    source: str
    reason: Literal["unknown", "ambiguous"]
    candidateIds: list[PartId]


class Catalog[Membership: MemberKey](DTO):
    revision: Annotated[int, Field(ge=0)]
    models: list[Machine]
    parts: list[Part]
    members: list[Membership]
    pending: list[Pending]

    @model_validator(mode="after")
    def valid_references(self):
        models = {row.id for row in self.models}
        parts = {row.id for row in self.parts}
        pairs = {(row.modelId, row.partId) for row in self.members}
        if len(models) != len(self.models) or len(parts) != len(self.parts):
            raise ValueError("目录身份重复")
        if len(pairs) != len(self.members) or any(
            m not in models or p not in parts for m, p in pairs
        ):
            raise ValueError("机型归属无效")
        if len({row.id for row in self.pending}) != len(self.pending) or any(
            row.modelId not in models or not parts.issuperset(row.candidateIds)
            for row in self.pending
        ):
            raise ValueError("待核机型或档案无效")
        return self


class MasterCatalog(Catalog[Member]):
    version: Annotated[int, Field(ge=1, le=1)]


class MasterCatalogV2(Catalog[EvidenceMember]):
    version: Annotated[int, Field(ge=2, le=2)]


class MasterCatalogV3(Catalog[ManagedMember]):
    version: Literal[3]


# 仅新版整机工作台请求扩展。旧 ITSP 会忽略 groups 参数，仍返回原 v3 字段。
class GroupedPart(Part):
    majorCategory: str = ""


def _group_name(value: str) -> str:
    # 与 ITSP 写入口一致，允许含连接符的 emoji，但不能整组只有不可见字符。
    if (
        value != value.strip() or value.startswith("\ufeff") or value.endswith("\ufeff")
        or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]", value)
        or not any(unicodedata.category(ch)[0] in "LNPS" for ch in value)
    ):
        raise ValueError("自定义组名无效")
    return value


class GroupedMember(ManagedMember):
    groupName: Annotated[
        str, Field(min_length=1, max_length=64), AfterValidator(_group_name)
    ] | None = None


class GroupedCatalog(Catalog[GroupedMember]):
    version: Literal[3]
    parts: list[GroupedPart]

    @model_validator(mode="after")
    def complete_group_snapshot(self):
        # 旧目录整体缺少扩展字段。新目录中只有显式 null 才表示自动分类。
        present = sum("majorCategory" in p.model_fields_set for p in self.parts)
        present += sum("groupName" in m.model_fields_set for m in self.members)
        if present not in (0, len(self.parts) + len(self.members)):
            raise ValueError("机型分组目录字段不完整")
        return self


class StockQuery(DTO):
    partIds: Annotated[list[PartId], Field(max_length=MAX_STOCK_BATCH)]


class StockItem(DTO):
    partId: PartId
    good: Quantity | None
    bad: Quantity | None


class CatalogUnavailable(Exception):
    pass


def _token_allowed(token: str) -> bool:
    return 32 <= len(token) <= 256 and all(0x21 <= ord(c) <= 0x7E for c in token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def dedicated_credentials(settings: Settings) -> tuple[str, str]:
    """各令牌只用于约定方向，误配成其他接口的已有凭据时拒绝该方向。"""
    outbound = settings.model_parts_itsp_catalog_token.get_secret_value()
    inbound = settings.model_parts_stock_token_sha256.get_secret_value().strip().lower()
    other = {
        secret.get_secret_value().strip().lower()
        for secret in (
            settings.catalog_sync_token_sha256,
            settings.gallery_integration_token_sha256,
            settings.cycle_sell_token_sha256,
        )
    }
    other.update(
        hash_token(value)
        for secret in (
            settings.itsp_catalog_token,
            settings.itsp_pn_master_token,
            settings.price_reference_token,
        )
        if (value := secret.get_secret_value())
    )
    outbound_hash = hash_token(outbound) if outbound else ""
    if re.fullmatch(r"[0-9a-f]{64}", inbound) and hmac.compare_digest(inbound, outbound_hash):
        return "", ""
    return (
        outbound if _token_allowed(outbound) and outbound_hash not in other else "",
        inbound if re.fullmatch(r"[0-9a-f]{64}", inbound) and inbound not in other else "",
    )


async def _raw_catalog(url: str, token: str, transport) -> bytes:
    headers = {"Authorization": "Bearer " + token, "Accept-Encoding": "identity"}
    async with (
        asyncio.timeout(HTTP_TIMEOUT),
        httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if (
            response.status_code != 200
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            raise ValueError("读取机型目录失败")
        length = response.headers.get("content-length")
        if length is not None and not 0 <= int(length) <= CATALOG_MAX_BYTES:
            raise ValueError("机型目录过大")
        body = bytearray()
        # 部分 HTTP transport（如预读缓存或测试）已持有未压缩的响应内容。
        if response.is_stream_consumed:
            if len(response.content) > CATALOG_MAX_BYTES:
                raise ValueError("机型目录过大")
            return response.content
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > CATALOG_MAX_BYTES:
                raise ValueError("机型目录过大")
            body.extend(chunk)
        return bytes(body)


def fetch_master_catalog(
    settings: Settings,
    *,
    version: int = 1,
    groups: bool = False,
    transport=None,
) -> MasterCatalog | MasterCatalogV2 | MasterCatalogV3 | GroupedCatalog:
    token, _ = dedicated_credentials(settings)
    if not settings.model_parts_itsp_catalog_url or not token:
        raise CatalogUnavailable("主库机型目录未配置")
    url = urlsplit(str(settings.model_parts_itsp_catalog_url))
    path = re.sub(r"/v[123]/catalog$", f"/v{version}/catalog", url.path)
    schema = {1: MasterCatalog, 2: MasterCatalogV2, 3: MasterCatalogV3}[version]
    if version == 3 and groups:
        query = f"{url.query}&groups=true" if url.query else "groups=true"
        url = url._replace(query=query)
        schema = GroupedCatalog
    try:
        raw = asyncio.run(_raw_catalog(url._replace(path=path).geturl(), token, transport))
        return schema.model_validate_json(raw)
    except (TimeoutError, httpx.HTTPError, ValueError):
        raise CatalogUnavailable("主库机型目录暂不可用") from None


def read_stock(database: Session, ids: list[str]) -> dict[str, tuple[int | None, int | None]]:
    quantities = dict.fromkeys(ids, (None, None))
    if not quantities:
        return quantities
    # 任意长度的机型清单用一个 PostgreSQL 数组参数，同一备件只读取一次数量。
    lookup_ids = bindparam("part_ids", type_=ARRAY(BigInteger))
    stmt = (
        select(
            CatalogPartLink.part_id,
            func.max(SKU.qty_on_hand).filter(SKU.grade == "good"),
            func.max(SKU.qty_on_hand).filter(SKU.grade == "bad"),
        )
        .join(PN, PN.id == CatalogPartLink.pn_id)
        .outerjoin(SKU, SKU.pn_id == PN.id)
        .where(
            CatalogPartLink.source_namespace == "itsp",
            CatalogPartLink.status == "active",
            CatalogPartLink.part_id == any_(lookup_ids),
            PN.catalog_active.is_(True),
            PN.merged_into_id.is_(None),
        )
        .group_by(CatalogPartLink.part_id)
    )
    for part_id, good, bad in database.execute(stmt, {"part_ids": [int(i) for i in quantities]}):
        quantities[str(part_id)] = (good, bad)
    return quantities
