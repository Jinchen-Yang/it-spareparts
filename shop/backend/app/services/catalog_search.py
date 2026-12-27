"""实收商品的本地检索：完整编号优先，辅助编号只用于检索而不决定身份。"""

from sqlalchemy import Text, and_, case, cast, or_, select, union_all

from app.models import PN
from app.services.pn import normalize_pn


def active_catalog():
    # 与 ix_pn_search_trgm 的部分索引谓词保持相同表达式。
    return PN.catalog_active, PN.merged_into_id.is_(None)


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
    # 投影已包含全部商品字段及辅助 PN；多字段 OR 会阻止使用投影上的 GIN。
    # 每个词仍可命中不同字段；不删除 PN 内部空格，不缩减短中文/通配语义。
    projected = and_(*(PN.search_text.ilike(like_pattern(term), escape="\\") for term in terms))
    # 空投影的历史记录继续可查。JSON 文本语法（如 "接口":）仍使用旧字段
    # 规则；正常业务关键词走投影，不逐行转换 JSON 和反复执行九组 ILIKE。
    compatibility = not set(normalized).isdisjoint('"\\{}[]:,')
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
    legacy = and_(
        *[
            or_(*(field.ilike(like_pattern(term), escape="\\") for field in fields))
            for term in terms
        ]
    )
    # 每个分支独立筛选 ID，保留投影 GIN 的使用机会；兼容空投影和别名
    # 均由同一条 SQL 解析，不为常见的“没有旧记录/没有别名”额外往返。
    matches = [select(PN.id).where(*active_catalog(), legacy if compatibility else projected)]
    if not compatibility:
        matches.append(select(PN.id).where(*active_catalog(), PN.search_text == "", legacy))
    # 只沿人工 merged_into_id；UNION 去重使损坏的循环链也能有限结束，
    # 仅真实末端主记录可作为候选，绝不沿下单 PN 推导等价关系。
    aliases = (
        select(PN.id, PN.merged_into_id)
        .where(
            PN.merged_into_id.is_not(None),
            PN.pn_norm.ilike(like_pattern(normalized), escape="\\"),
        )
        .cte("search_alias_chain", recursive=True)
    )
    aliases = aliases.union(
        select(PN.id, PN.merged_into_id).join(aliases, PN.id == aliases.c.merged_into_id)
    )
    matches.append(select(aliases.c.id).where(aliases.c.merged_into_id.is_(None)))
    predicate = PN.id.in_(union_all(*matches))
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
        if any(
            _wildcard_match(normalize_pn(value), f"*{term}*")
            if "*" in term or "?" in term
            else term in normalize_pn(value)
            for term in terms
        )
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
