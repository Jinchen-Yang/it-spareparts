"""读写两条路径统一使用同一个挂牌版本及最新任务排序。"""

from hashlib import sha256

from sqlalchemy import select

from app.cycle_sell_models import CycleSellListing
from app.xianguanjia_models import XgjPublishJob


def listing_revision(listing: CycleSellListing | None, job: XgjPublishJob | None) -> str | None:
    if listing is None:
        return None
    snapshot = (
        str(listing.id),
        listing.publish_status,
        listing.external_listing_id or "",
        listing.updated_at.isoformat(),
        str(job.id) if job is not None else "",
        job.status if job is not None else "",
    )
    return sha256("|".join(snapshot).encode()).hexdigest()


def latest_job(listing_id):
    return (
        select(XgjPublishJob)
        .where(XgjPublishJob.listing_id == listing_id)
        .order_by(XgjPublishJob.created_at.desc(), XgjPublishJob.id.desc())
        .limit(1)
    )
