"""PN 通用主图不使用瑕疵图；候选图与已删除图片不计入图库。"""

from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import load_only, selectinload

from app.models import PN, Image
from app.schemas import ListingText, PnDetail, PnResponse
from app.services.catalog_display import display_summary
from app.services.gallery import serialize_image
from app.services.storage import Storage
from app.xgj.listing_description import (
    standard_listing_copy,
    validate_listing_description,
    validate_listing_title,
)

# 搜索仍返回完整 PnResponse，只读取这份契约和两项展示计算真正需要的列。
# 原 Excel 描述、AI 原始资料、完整上游响应不应随每次联想进入应用进程。
_SEARCH_FIELDS = tuple(name for name in PnResponse.model_fields if hasattr(PN, name))
_SEARCH_CATALOG_FIELDS = (
    "manual_catalog",
    "field_sources",
    "source_conflicts",
    "ai_field_revisions",
    "specs_validation_text",
)


def main_image_id_statement():
    return (
        select(Image.id)
        .where(Image.pn_id == PN.id, Image.status == "gallery", Image.is_defect.is_(False))
        .order_by(Image.sort_order, Image.created_at, Image.id)
        .limit(1)
        .correlate(PN)
        .scalar_subquery()
    )


def search_rows_statement():
    columns = [
        getattr(PN, name) for name in (*_SEARCH_FIELDS, *_SEARCH_CATALOG_FIELDS) if name != "skus"
    ]
    return (
        select(PN, Image, PN.itsp_snapshot["needs_review"].label("upstream_review"))
        .outerjoin(Image, Image.id == main_image_id_statement())
        .options(load_only(*columns, raiseload=True), selectinload(PN.skus))
    )


def serialize_search_row(pn, main_image, upstream_review, storage):
    from app.services.catalog_tasks import completeness

    # 上游完整 JSON 不参与完整度，只有这个布尔/缺省标记；不修改 ORM 对象。
    view = SimpleNamespace(
        **{name: getattr(pn, name) for name in (*_SEARCH_FIELDS, *_SEARCH_CATALOG_FIELDS)},
        itsp_snapshot={"needs_review": upstream_review},
    )
    result = PnResponse.model_validate(view)
    result.catalog_completeness = completeness(view)
    result.display_summary = display_summary(view)
    result.main_image = serialize_image(main_image, storage) if main_image else None
    return result


def serialize_pn(
    pn: PN, storage: Storage, *, detail: bool = True, master_part_id: int | None = None
) -> PnResponse:
    gallery = sorted(
        (image for image in pn.images if image.status == "gallery"),
        key=lambda image: (image.sort_order, image.created_at, image.id),
    )
    main = next((image for image in gallery if not image.is_defect), None)
    from app.services.catalog_tasks import completeness

    base = PnResponse.model_validate(pn)
    base.master_part_id = master_part_id
    base.catalog_completeness = completeness(pn)
    base.display_summary = display_summary(pn)
    base.main_image = serialize_image(main, storage) if main else None
    if not detail:
        return base
    standard = standard_listing_copy(pn)
    # 手机复制和库房编辑共用对客模板，保留原 SKU 历史描述供管理员核对。
    try:
        listing_copy = ListingText(
            title=validate_listing_title(standard.title),
            description=validate_listing_description(standard.description),
        )
    except ValueError:
        listing_copy = ListingText(title="", description="")
    return PnDetail(
        **base.model_dump(),
        listing_copy=listing_copy,
        images=[serialize_image(image, storage) for image in gallery],
        candidates=[
            serialize_image(image, storage) for image in pn.images if image.status == "candidate"
        ],
    )
