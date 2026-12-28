"""贴码图识别只返回候选，最终 PN 由员工明确选择。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.image_schemas import MatchedPn
from app.schema_base import StrictInput


class RecognizeInput(StrictInput):
    upload_id: UUID


class RecognizedCandidate(BaseModel):
    raw_pn: str
    pn_norm: str
    confidence: float
    pn: MatchedPn | None = None
    match_type: Literal["exact", "similar", "new"] = "new"
    # 品类一致性只由服务端按识别品类与库内归并大类比对得出；None 表示没有
    # 可信识别品类或 PN 品类未知，前端呈现为「品类未知/无判定」。
    category_consistency: Literal["consistent", "mismatch", "unknown"] | None = None


class RecognizeResponse(BaseModel):
    candidates: list[RecognizedCandidate]
    # 图片所示物品的规范大类（服务端归并，图片文字本身不可信）；None 或
    # "unknown" 表示模型未给出可信品类。
    item_category: str | None = None
    category_confidence: float | None = None
