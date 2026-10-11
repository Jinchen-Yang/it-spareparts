"""PN 通用主图不使用瑕疵图；候选图与已删除图片不计入图库。"""

from app.models import PN
from app.schemas import PnDetail, PnResponse
from app.services.catalog_display import display_summary
from app.services.gallery import serialize_image
from app.services.storage import Storage


def serialize_pn(pn: PN, storage: Storage, *, detail: bool = True) -> PnResponse:
    gallery = sorted(
        (image for image in pn.images if image.status == "gallery"),
        key=lambda image: (image.sort_order, image.created_at, image.id),
    )
    main = next((image for image in gallery if not image.is_defect), None)
    base = PnResponse.model_validate(pn)
    base.display_summary = display_summary(pn)
    base.main_image = serialize_image(main, storage) if main else None
    if not detail:
        return base
    return PnDetail(
        **base.model_dump(),
        images=[serialize_image(image, storage) for image in gallery],
        candidates=[
            serialize_image(image, storage) for image in pn.images if image.status == "candidate"
        ],
    )
