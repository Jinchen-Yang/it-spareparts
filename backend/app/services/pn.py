"""PN 归一只统一连字符、空白和大小写，不删除内部空格或拆后缀。"""

import re

HYPHENS = str.maketrans(
    {char: "-" for char in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"}
)
IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|webp)\Z", re.IGNORECASE)


def normalize_pn(raw: str | None) -> str:
    return re.sub(
        r"\s+", " ", (raw or "").translate(HYPHENS).replace("\u00a0", " ").strip()
    ).upper()


def pn_from_filename(filename: str) -> tuple[str, str]:
    """只去除最后一个已知图片扩展名，保留编号、固件后缀和内部空格。"""
    raw_pn = IMAGE_EXTENSION.sub("", filename)
    return raw_pn, normalize_pn(raw_pn)


def create_pending_pn(session, pn_display, actor_id, source="manual", fields=None):
    """统一事务入口：明确选择新 PN 后创建零库存两规格并排队；调用方提交。"""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.agents.jobs import enqueue_research
    from app.models import PN, SKU
    from app.services.catalog import flatten, record_manual_catalog_fields, refresh_catalog
    from app.services.catalog_tasks import ensure_task, record_edits

    normalized = normalize_pn(pn_display)
    if not normalized or len(normalized) > 256:
        raise HTTPException(422, "请填写有效的完整 PN（最多 256 个字符）")
    pn = session.scalar(select(PN).where(PN.pn_norm == normalized).with_for_update())
    if pn is not None:
        if pn.catalog_active or pn.merged_into_id is not None:
            raise HTTPException(409, "该 PN 已存在，请打开已有商品并确认")
        pn.catalog_active = True
    else:
        pn = PN(
            pn_display=pn_display,
            pn_norm=normalized,
            created_by=actor_id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        session.add(pn)
    session.flush()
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
    enqueue_research(session, pn, priority=10)
    return pn
