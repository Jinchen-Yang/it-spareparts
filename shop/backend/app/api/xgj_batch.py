"""批次负责一次确认和可重放的回执，远端执行仍由单条挂牌任务完成。"""

import json
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models import PN, SKU
from app.xgj.listing_offer import balances_for_publication
from app.xgj.publish_receipts import WAIT_PHASES, requires_review
from app.xgj_batch_models import XgjListingBatch
from app.xianguanjia_models import XgjPublishJob


class BatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku_id: UUID
    action: Literal["publish", "delist"]
    # 逐行按原有单项契约校验，避免一条错误的价格使整批无法出具回执。
    payload: dict


def _shop_key_from_payload(payload: object, default_shop: str = "") -> str | object:
    raw = payload.get("shop") if isinstance(payload, dict) else None
    if raw is None:
        return default_shop
    if isinstance(raw, str):
        return raw.strip() or default_shop
    return object()


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    items: list[BatchItem] = Field(min_length=1, max_length=200)

    def check_distinct(self, default_shop: str = "") -> None:
        keys = set()
        for row in self.items:
            shop_key = _shop_key_from_payload(row.payload, default_shop)
            if not isinstance(shop_key, str):
                # 非字符串 shop 交由单行校验报错，不与合法行误撞
                continue
            key = (row.sku_id, shop_key)
            if key in keys:
                raise HTTPException(422, "同一批次中同一 SKU 在同一店铺只能操作一次")
            keys.add(key)

    @model_validator(mode="after")
    def distinct(self):
        keys = set()
        for row in self.items:
            shop_key = _shop_key_from_payload(row.payload)
            if not isinstance(shop_key, str):
                continue
            key = (row.sku_id, shop_key)
            if key in keys:
                raise ValueError("同一批次中同一 SKU 在同一店铺只能操作一次")
            keys.add(key)
        return self


def batch_results(session, batches):
    job_ids = [UUID(row["job_id"]) for b in batches for row in b.items if row["job_id"]]
    jobs = {
        str(job.id): job
        for job in session.execute(
            select(
                XgjPublishJob.id,
                XgjPublishJob.status,
                XgjPublishJob.error,
                XgjPublishJob.action,
                XgjPublishJob.request,
                XgjPublishJob.result,
            ).where(XgjPublishJob.id.in_(job_ids))
        )
    }
    output = []
    for batch in batches:
        rows = []
        for row in batch.items:
            item = dict(row, awaiting_readback=False)
            if row["job_id"]:
                job = jobs.get(row["job_id"])
                if job is None:
                    item.update(status="needs_review", error="未找到原任务，请核对挂牌")
                else:
                    review = requires_review(job)
                    item.update(
                        status="needs_review" if review else job.status,
                        error=job.error,
                        awaiting_readback=not review and job.status == "running"
                        and job.result.get("phase") in WAIT_PHASES,
                    )
            rows.append(item)
        output.append(
            {
                "request_id": batch.request_id,
                "created_at": batch.created_at,
                "items": rows,
            }
        )
    return output


def _replay(session, batch, digest):
    if batch.request_hash != digest:
        raise HTTPException(409, "该批次号对应其他操作，请核对原批次")
    return batch_results(session, [batch])[0]


def submit_batch(request, admin_id: UUID, payload: BatchInput, queue_one):
    default_shop = request.app.state.settings.xgj_open_api_shop.strip()
    payload.check_distinct(default_shop)
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    digest = sha256(canonical.encode()).hexdigest()
    sessions = request.app.state.database.sessions
    key = {"created_by": admin_id, "request_id": payload.request_id}
    with sessions() as session:
        existing = session.get(XgjListingBatch, key)
        if existing:
            return _replay(session, existing, digest)

        balances = balances_for_publication(
            session,
            request.app.state.settings,
            [i.sku_id for i in payload.items if i.action == "publish"],
        )
    with sessions.begin() as session:
        inserted = session.scalar(
            insert(XgjListingBatch)
            .values(**key, request_hash=digest, items=[])
            .on_conflict_do_nothing()
            .returning(XgjListingBatch.request_id)
        )
        batch = session.get(XgjListingBatch, key)
        if not inserted:
            return _replay(session, batch, digest)

        info = {
            row.id: row
            for row in session.execute(
                select(SKU.id, SKU.grade, PN.pn_display, PN.id.label("pn_id"))
                .join(PN, PN.id == SKU.pn_id)
                .where(SKU.id.in_([item.sku_id for item in payload.items]))
            )
        }

        def item_shop(item):
            key_val = _shop_key_from_payload(item.payload, default_shop)
            return key_val if isinstance(key_val, str) else None

        # 与合并、仓库改价、其他批次使用一致的 PN 锁顺序。回执按原顺序展示。
        def lock_order(item):
            row = info.get(item.sku_id)
            shop = item_shop(item)
            return (row.pn_id.int if row else -1, item.sku_id, shop if shop is not None else "")

        receipts = {}
        ordered_items = list(enumerate(payload.items))
        for idx, item in sorted(ordered_items, key=lambda pair: lock_order(pair[1])):
            row = info.get(item.sku_id)
            shop = item_shop(item)
            result = {
                "sku_id": str(item.sku_id),
                "shop": shop or None,
                "pn": row.pn_display if row else None,
                "quality": row.grade if row else None,
                "action": item.action,
                "job_id": None,
                "status": "rejected",
                "error": None,
            }
            try:
                with session.begin_nested():
                    job = queue_one(session, item, admin_id, request, balances.get(item.sku_id))
                result.update(job_id=str(job["job_id"]), status=job["status"])
            except ValidationError:
                result["error"] = "操作参数不正确，请核对数量、价格、类目、文案和版本"
            except HTTPException as exc:
                result["error"] = (
                    exc.detail if isinstance(exc.detail, str) else exc.detail["message"]
                )
            receipts[idx] = result
        batch.items = [receipts[idx] for idx in range(len(payload.items))]
        session.flush()
        return batch_results(session, [batch])[0]
