"""PN 归一只统一连字符、空白和大小写，不删除内部空格或拆后缀。"""

import re

HYPHENS = str.maketrans(
    {char: "-" for char in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"}
)
IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|webp)\Z", re.IGNORECASE)
# 与主数据库 backend/app/etl/cleaner.py 的 _VCODE_TOKEN 保持一致；两边同步修改。
_VCODE_TOKEN = re.compile(r"^V[0-9A-Z]{10,}$")


def normalize_pn(raw: str | None) -> str:
    return re.sub(
        r"\s+", " ", (raw or "").translate(HYPHENS).replace("\u00a0", " ").strip()
    ).upper()


def pn_from_filename(filename: str) -> tuple[str, str]:
    """只去除最后一个已知图片扩展名，保留编号、固件后缀和内部空格。"""
    raw_pn = IMAGE_EXTENSION.sub("", filename)
    return raw_pn, normalize_pn(raw_pn)


def itsp_vcode_base(pn_norm: str | None) -> str | None:
    """按主数据库 standardize_pn 规则去掉首个 V 码 token 及其后内容。

    仅用于目录导入发现既有候选；商城存盘 PN 永远使用 normalize_pn 的原值。
    首个 token 就是 V 码或没有 V 码时返回 None，表示没有可比较的截断基。
    """
    kept = []
    for token in (pn_norm or "").split():
        if _VCODE_TOKEN.match(token):
            return " ".join(kept) if kept else None
        kept.append(token)
    return None


def provision_catalog_pn(session, pn_display, actor_id, *, revive=True, refresh=True):
    """建号核心：归一化、行锁、新建或复活、两条零库存 SKU 与资料投影。

    人工建号（API）与目录导入（D-36 worker）共用同一身份规则；本函数不写
    人工字段、资料待办或字段审计，由调用方按各自口径补充并提交事务。
    revive=False 供目录导入使用：命中停用商品时不复活，交调用方转人工处置。
    refresh=False 供导入建号后由调用方写完快照再统一投影，避免新建行在
    同一事务里跑两次全量投影。返回 (PN, outcome)；outcome 为 created /
    revived / exists_active / exists_merged / exists_inactive。
    """
    from sqlalchemy import select

    from app.models import PN, SKU
    from app.services.catalog import refresh_catalog

    normalized = normalize_pn(pn_display)
    if not normalized or len(normalized) > 256:
        raise ValueError("无效 PN")
    pn = session.scalar(select(PN).where(PN.pn_norm == normalized).with_for_update())
    if pn is not None:
        if pn.catalog_active:
            return pn, "exists_active"
        if pn.merged_into_id is not None:
            return pn, "exists_merged"
        if not revive:
            return pn, "exists_inactive"
        pn.catalog_active = True
        outcome = "revived"
    else:
        pn = PN(
            pn_display=pn_display,
            pn_norm=normalized,
            created_by=actor_id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
        outcome = "created"
    session.flush()
    if refresh:
        refresh_catalog(session, pn)
    return pn, outcome


def create_pending_pn(session, pn_display, actor_id, source="manual", fields=None):
    """明确选择新 PN 后只创建零库存两规格和资料待办；调用方提交。"""
    from fastapi import HTTPException

    from app.services.catalog import flatten, record_manual_catalog_fields, refresh_catalog
    from app.services.catalog_tasks import ensure_task, record_edits

    normalized = normalize_pn(pn_display)
    if not normalized or len(normalized) > 256:
        raise HTTPException(422, "请填写有效的完整 PN（最多 256 个字符）")
    pn, outcome = provision_catalog_pn(session, pn_display, actor_id)
    if outcome in {"exists_active", "exists_merged"}:
        raise HTTPException(409, "该 PN 已存在，请打开已有商品并确认")
    changes = {
        name: value
        for name, value in (fields or {}).items()
        if name in {"brand", "manufacturer", "category_major", "category_minor", "summary", "specs"}
        and value
    }
    before = flatten({name: getattr(pn, name) for name in (*changes, "specs")})
    record_manual_catalog_fields(pn, changes)
    refresh_catalog(session, pn)
    record_edits(session, pn, actor_id, before, flatten(changes))
    ensure_task(session, pn)
    return pn
