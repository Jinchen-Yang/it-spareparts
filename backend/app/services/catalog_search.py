"""实收商品的本地检索：完整编号优先，辅助编号只用于检索而不决定身份。"""

from sqlalchemy import Text, and_, case, cast, or_, select

from app.models import PN
from app.services.alias_guard import resolve_pn
from app.services.pn import normalize_pn


def like_pattern(value: str, *, surround: bool = True) -> str:
    """只开放 * / ? 通配，SQL 自带的 % / _ / 反斜线保持字面。"""
    escaped = "".join(
        "%" if c == "*" else "_" if c == "?" else "\\" + c if c in "%_\\" else c for c in value
    )
    return f"%{escaped}%" if surround else escaped


def query_parts(database, q: str):
    normalized = normalize_pn(q)
    if not normalized or not normalized.strip("*? "):
        return None, PN.created_at.desc()
    terms = normalized.split()
    # 每个词必须命中某个商品字段；无需把完整 PN 的内部空格删掉。
    fields = [
        PN.pn_norm,
        PN.search_text,
        PN.brand,
        PN.manufacturer,
        PN.summary,
        PN.category_major,
        PN.category_minor,
        cast(PN.specs, Text),
        cast(PN.ordered_pns, Text),
    ]
    predicate = and_(
        *[
            or_(*(field.ilike(like_pattern(term), escape="\\") for field in fields))
            for term in terms
        ]
    )
    # 延续人工已确认的别名链；从不把下单 PN 推断成别名链。
    aliases = database.scalars(
        select(PN).where(
            PN.merged_into_id.is_not(None),
            PN.pn_norm.ilike(like_pattern(normalized), escape="\\"),
        )
    ).all()
    roots = {resolve_pn(database, alias.id).id for alias in aliases}
    if roots:
        predicate = or_(predicate, PN.id.in_(roots))
    rank = case(
        (PN.pn_norm == normalized, 0),
        (PN.ordered_pns.contains([normalized]), 1),
        (PN.pn_norm.ilike(like_pattern(normalized, surround=False) + "%", escape="\\"), 2),
        (PN.pn_norm.ilike(like_pattern(normalized), escape="\\"), 3),
        (cast(PN.ordered_pns, Text).ilike(like_pattern(normalized), escape="\\"), 4),
        else_=5,
    )
    return predicate, rank


def matched_orders(pn: PN, q: str) -> list[str]:
    terms = [term for term in normalize_pn(q).split() if term.strip("*?")]
    return [
        value
        for value in (pn.ordered_pns or [])
        if any(_wildcard_match(normalize_pn(value), f"*{term}*") for term in terms)
    ]


def _wildcard_match(value: str, pattern: str) -> bool:
    """仅支持 * 和 ?；动态规划避免多星号正则的指数回溯。"""
    previous = [True] + [False] * len(value)
    for token in pattern:
        current = [token == "*" and previous[0]] + [False] * len(value)
        for index, char in enumerate(value, 1):
            current[index] = (
                previous[index] or current[index - 1]
                if token == "*"
                else previous[index - 1] and (token == "?" or token == char)
            )
        previous = current
    return previous[-1]
