"""贴码候选只按编号推荐已有商品，不推断同款或修改任何商品关系。"""

import re

from sqlalchemy import Text, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.image_schemas import MatchedPn
from app.models import PN
from app.recognize_schemas import RecognizedCandidate
from app.services.pn import normalize_pn

MAX_EXISTING = 5
_POOL_LIMIT = 96
_COLUMNS = (
    PN.id,
    PN.pn_display,
    PN.pn_norm,
    PN.brand,
    PN.category_major,
    PN.catalog_active,
    PN.merged_into_id,
    PN.ordered_pns,
)


def _approximate_allowed(value: str) -> bool:
    # 过短、纯名称/标点没有可靠的型号线索；它们仍可命中完整编号。
    alnum = re.sub(r"[^A-Z0-9]", "", value)
    return (
        len(alnum) >= 4
        and len(set(alnum)) > 1
        and any(char.isdigit() for char in alnum)
        and re.fullmatch(r"[A-Z0-9][A-Z0-9 ._+/\-]*", value) is not None
    )


def _literal_contains(value: str) -> str:
    return "%" + "".join("\\" + char if char in "%_\\" else char for char in value) + "%"


def _pool(database: Session, query: str):
    if not any(char.isalnum() for char in query):
        return []
    canonical = and_(PN.catalog_active.is_(True), PN.merged_into_id.is_(None))
    # 已确认人工 alias 可沿 merged_into_id 找主商品；下单编号仅取主商品的直接关系。
    usable = or_(canonical, PN.merged_into_id.is_not(None))
    exact = PN.pn_norm == query
    ordered_exact = and_(canonical, PN.ordered_pns.contains([query]))
    exact_rank = case((exact, 0), (ordered_exact, 1), else_=2)
    predicate = or_(exact, ordered_exact)
    rank = None
    if _approximate_allowed(query):
        order_text = case((canonical, cast(PN.ordered_pns, Text)), else_="")
        rank = func.greatest(
            func.public.word_similarity(query, PN.pn_norm),
            func.public.word_similarity(query, order_text),
        )
        predicate = or_(
            predicate,
            PN.pn_norm.like(_literal_contains(query), escape="\\"),
            rank >= 0.2,
        )
    # SQL 只返回有限的身份字段；描述、品牌、参数不参与召回，亦不全量加载 ORM。
    ordering = [exact_rank]
    if rank is not None:
        ordering.append(rank.desc())
    return database.execute(
        select(*_COLUMNS)
        .where(usable, predicate)
        .order_by(*ordering, PN.pn_norm, PN.id)
        .limit(_POOL_LIMIT)
    ).mappings().all()


def _distance(left: str, right: str, limit: int) -> int | None:
    """带宽不超过 2 * limit + 1，长共同前缀不会触发完整二维矩阵。"""
    if abs(len(left) - len(right)) > limit:
        return None
    infinity = limit + 1
    previous = {j: j for j in range(min(len(right), limit) + 1)}
    for i, a in enumerate(left, 1):
        current = {0: i} if i <= limit else {}
        for j in range(max(1, i - limit), min(len(right), i + limit) + 1):
            current[j] = min(
                current.get(j - 1, infinity) + 1,
                previous.get(j, infinity) + 1,
                previous.get(j - 1, infinity) + (a != right[j - 1]),
            )
        if min(current.values(), default=infinity) > limit:
            return None
        previous = current
    distance = previous.get(len(right), infinity)
    return distance if distance <= limit else None


def _match(query: str, identity: str, *, confirmed: bool):
    if query == identity:
        # 下单整值命中只表示曾收到了该商品，不构成编号等价。
        return (0 if confirmed else 1, 0, 0)
    if not _approximate_allowed(query):
        return None
    segments = re.findall(r"[A-Z0-9]+", identity)
    if query in segments:
        return (1, 0, len(identity) - len(query))
    limit = 1 if len(query) <= 5 else 2
    matches = []
    for value in {identity, *segments}:
        if not _approximate_allowed(value):
            continue
        distance = _distance(query, value, limit)
        if distance is not None:
            matches.append((2, distance, abs(len(value) - len(query))))
    return min(matches) if matches else None


def _root(database: Session, row, cache):
    seen = set()
    while row is not None and row["id"] not in seen and len(seen) < 64:
        seen.add(row["id"])
        target = row["merged_into_id"]
        if target is None:
            return row if row["catalog_active"] else None
        if target not in cache:
            cache[target] = database.execute(
                select(*_COLUMNS).where(PN.id == target)
            ).mappings().one_or_none()
        row = cache[target]
    # 损坏/环形 alias 不应把未知身份推荐给员工。
    return None


def match_recognized_candidates(
    database: Session, candidates: list[RecognizedCandidate]
) -> list[RecognizedCandidate]:
    cache = {}
    existing = {}
    exact_queries = set()
    for index, candidate in enumerate(candidates):
        rows = _pool(database, candidate.pn_norm)
        cache.update({row["id"]: row for row in rows})
        for row in rows:
            identities = [(row["pn_norm"], True)]
            if row["catalog_active"] and row["merged_into_id"] is None:
                identities.extend(
                    (normalize_pn(value), False)
                    for value in (row["ordered_pns"] or [])
                    if isinstance(value, str)
                )
            scores = [
                score
                for identity, confirmed in identities
                if (score := _match(candidate.pn_norm, identity, confirmed=confirmed)) is not None
            ]
            if not scores or (root := _root(database, row, cache)) is None:
                continue
            score = min(scores)
            if score[0] == 0:
                exact_queries.add(candidate.pn_norm)
            rank = (*score[:2], -candidate.confidence, index, score[2], root["pn_norm"], root["id"])
            result = candidate.model_copy(
                update={
                    "match_type": "exact" if score[0] == 0 else "similar",
                    "pn": MatchedPn(
                        id=root["id"],
                        pn_display=root["pn_display"],
                        pn_norm=root["pn_norm"],
                        brand=root["brand"],
                        category_major=root["category_major"],
                    ),
                }
            )
            previous = existing.get(root["id"])
            if previous is None or rank < previous[0]:
                existing[root["id"]] = (rank, result)
    # 先判定全部 exact 再截已有组，避免第六个已知编号被错误呈现为“新 PN”。
    known = [item[1] for item in sorted(existing.values(), key=lambda item: item[0])[:MAX_EXISTING]]
    new = sorted(
        (candidate for candidate in candidates if candidate.pn_norm not in exact_queries),
        key=lambda candidate: -candidate.confidence,
    )
    return known + [
        candidate.model_copy(update={"match_type": "new", "pn": None}) for candidate in new
    ]
