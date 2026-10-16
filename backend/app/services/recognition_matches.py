"""贴码候选只按编号推荐已有商品，不推断同款或修改任何商品关系。

品类口径（2026-10-16）：识别品类可信时，品类不符的近似匹配不再与正确候选
平级出现；完全相同编号（exact）即便品类不符也保留并标注，可能是库里品类
错了，但在同层级内排到一致与未知之后。PN 自身品类为空或无法归并时按
「品类未知」呈现，不当成一致。同层级排序为一致在前、未知居中、不符垫后，
识别置信度不能让品类不符的命中翻盘。
"""

import re

from sqlalchemy import Text, and_, case, cast, func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.image_schemas import MatchedPn
from app.models import PN
from app.recognize_schemas import RecognizedCandidate
from app.services.pn import normalize_pn
from app.services.recognition_categories import UNKNOWN_CATEGORY, canonical_category

MAX_EXISTING = 5
_POOL_LIMIT = 96
# 识别品类参与比对的最低置信度；取值待业务方确认，先按生产试运行 0.99 的
# 余量保守取 0.6，低置信度或 unknown 一律退回无品类行为。
CATEGORY_CONFIDENCE_MIN = 0.6
# 两处编辑距离的近似仍要求较长公共前缀：型号主体（品牌+家族段）一致时差异
# 多为容量/版本尾缀（HUC101812…→HUC101818…）；前缀很短的两处替换通常是
# 不同型号（P00643-003→P00653-001、760657-001→762457-001），不作为近似推荐。
_SIMILAR_TWO_EDIT_PREFIX = 6
_COLUMNS = (
    PN.id,
    PN.pn_display,
    PN.pn_norm,
    PN.brand,
    PN.category_major,
    PN.category_minor,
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


def _pool_statement(query: str, index: int):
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
    return (
        select(literal(index).label("pool_index"), *_COLUMNS)
        .where(usable, predicate)
        .order_by(*ordering, PN.pn_norm, PN.id)
        .limit(_POOL_LIMIT)
    )


def _pools(database: Session, queries: list[str]) -> dict[int, list]:
    # 全部候选合并为一条 UNION ALL 语句：每个分支保持原召回语义与 96 行上限，
    # 一次往返替代逐候选串行查询；最终排序只由 rank 决定，不依赖分支顺序。
    statements = [
        _pool_statement(query, index)
        for index, query in enumerate(queries)
        if any(char.isalnum() for char in query)
    ]
    if not statements:
        return {}
    pools: dict[int, list] = {}
    for row in database.execute(union_all(*statements)).mappings().all():
        pools.setdefault(row["pool_index"], []).append(row)
    return pools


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


def _common_prefix_length(left: str, right: str) -> int:
    index = 0
    limit = min(len(left), len(right))
    while index < limit and left[index] == right[index]:
        index += 1
    return index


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
        if distance is None:
            continue
        if distance >= 2 and _common_prefix_length(query, value) < _SIMILAR_TWO_EDIT_PREFIX:
            continue
        matches.append((2, distance, abs(len(value) - len(query))))
    return min(matches) if matches else None


def _resolve_roots(database: Session, rows, cache) -> None:
    # 逐层批量补齐 alias 链上的主商品行，替代每个别名一次查询。
    depth = 0
    while depth < 64:
        depth += 1
        missing = {
            row["merged_into_id"]
            for row in rows
            if row is not None and row["merged_into_id"] is not None
        } - set(cache)
        pulled = [row for row in cache.values() if row is not None]
        missing |= {
            row["merged_into_id"]
            for row in pulled
            if row["merged_into_id"] is not None
        } - set(cache)
        if not missing:
            return
        fetched = {
            row["id"]: row
            for row in database.execute(
                select(*_COLUMNS).where(PN.id.in_(missing))
            ).mappings().all()
        }
        for identifier in missing:
            cache[identifier] = fetched.get(identifier)
        rows = list(fetched.values())


def _root(row, cache):
    seen = set()
    while row is not None and row["id"] not in seen and len(seen) < 64:
        seen.add(row["id"])
        target = row["merged_into_id"]
        if target is None:
            return row if row["catalog_active"] else None
        row = cache.get(target)
    # 损坏/环形 alias 不应把未知身份推荐给员工。
    return None


def match_recognized_candidates(
    database: Session,
    candidates: list[RecognizedCandidate],
    *,
    item_category: str | None = None,
    category_confidence: float | None = None,
) -> list[RecognizedCandidate]:
    category_trusted = (
        isinstance(item_category, str)
        and item_category not in ("", UNKNOWN_CATEGORY)
        and type(category_confidence) in (int, float)
        and CATEGORY_CONFIDENCE_MIN <= category_confidence <= 1
    )
    cache: dict = {}
    existing = {}
    exact_queries = set()
    pools = _pools(database, [candidate.pn_norm for candidate in candidates])
    roots = []
    for index, candidate in enumerate(candidates):
        for row in pools.get(index, []):
            cache[row["id"]] = row
            roots.append(row)
    _resolve_roots(database, roots, cache)
    for index, candidate in enumerate(candidates):
        for row in pools.get(index, []):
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
            if not scores or (root := _root(row, cache)) is None:
                continue
            score = min(scores)
            consistency = None
            if category_trusted:
                pn_category = canonical_category(root["category_major"], root["category_minor"])
                consistency = (
                    "unknown"
                    if pn_category is None
                    else "consistent"
                    if pn_category == item_category
                    else "mismatch"
                )
            if score[0] != 0 and consistency == "mismatch":
                # 有意行为：这里剔除的“近似”包含下单编号的整值与分段命中
                # （两者 score[0]==1，match_type 同样按 similar 呈现）——下单
                # 编号只是辅助编号、不构成编号等价，不能凭它跨品类推荐商品；
                # 只有 exact（实收编号整值命中）在品类不符时保留并显著标注，
                # 交给人工核对是否库内品类错了。被剔除候选的原识别值仍保留
                # 在新 PN 列表，不会凭空消失。
                continue
            if score[0] == 0:
                exact_queries.add(candidate.pn_norm)
            # 品类一致性参与同层级排序：一致在前、未知居中、不符垫后，识别
            # 置信度不能让品类不符的 exact 命中翻盘；品类不可信（consistency
            # 为 None）时取 0，不影响既有排序。
            category_rank = {"consistent": 0, "unknown": 1, "mismatch": 2}.get(consistency, 0)
            rank = (
                *score[:2],
                category_rank,
                -candidate.confidence,
                index,
                score[2],
                root["pn_norm"],
                root["id"],
            )
            result = candidate.model_copy(
                update={
                    "match_type": "exact" if score[0] == 0 else "similar",
                    "category_consistency": consistency,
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
