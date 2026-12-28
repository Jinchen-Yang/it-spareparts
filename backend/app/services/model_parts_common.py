"""机型清单命令和备件池管理共用的机型写入规则与原始归属快照。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.model_parts import MachineModel, MachineModelName
from app.schemas.model_parts import Create
from app.services import model_parts_catalog as catalog


def compact(value):
    return "".join(catalog.key(value).split())


def create_model(db: Session, body: Create):
    brand_key = compact(body.brand)
    if brand_key in {"h3c", "华三", "新华三"}:
        brand_key = "h3c"
    names = {}
    for value in [body.name, *body.aliases]:
        names.setdefault(compact(value), value)
    if any(len((brand_key + name).encode()) > 2048 for name in names):
        raise HTTPException(422, "规范化后的品牌或机型名称过长")
    existing = db.scalar(
        select(MachineModelName).where(
            MachineModelName.brand_key == brand_key, MachineModelName.name_key.in_(names)
        )
    )
    if existing:
        raise HTTPException(409, "该品牌下已有同名机型或搜索别名")
    model = MachineModel(brand=body.brand, name=body.name)
    db.add(model)
    db.flush()
    db.add_all(
        MachineModelName(
            model_id=model.id, brand_key=brand_key, name_key=key, name=name, is_primary=name == body.name
        )
        for key, name in names.items()
    )
    return {"modelId": str(model.id)}, True, {}


def original_snapshot(member, stored):
    return {
        "modelId": str(member.model_id),
        "partId": str(member.part_id),
        "rawPns": list(member.raw_pns),
        "quantity": member.quantity,
        "quantityNeedsReview": member.quantity_needs_review,
        "note": member.note,
        "groupName": member.group_name,
        "position": member.position,
        "condition": member.condition,
        "source": member.source,
        "evidence": catalog.origin_evidence(member, stored),
    }


def require_model(db, model_id):
    model = db.get(MachineModel, int(model_id))
    if model is None:
        raise HTTPException(404, "机型不存在，请刷新目录")

    if model.archived_at is not None:
        raise HTTPException(409, "机型已归档或合并，请刷新目录")
    return model
