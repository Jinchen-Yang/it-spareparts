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


class RecognizeResponse(BaseModel):
    candidates: list[RecognizedCandidate]
