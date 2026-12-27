"""Shop-specific listing copy with compatibility for existing task snapshots."""

import re
from dataclasses import dataclass
from unicodedata import category, normalize

from app.services.catalog_display import catalog_parts

DESCRIPTION_MIN = 5
DESCRIPTION_MAX = 5000
TITLE_MAX = 60
COPY_REJECTION = "商品文案只写型号与规格"

# 否定、未知和免责声明也不能出现在对客文案中。内部档位与来源仍保存在档案中。
_EXCLUDED = re.compile(
    r"好件|坏件|好坏|好品|坏品|良品|件况|成色|成新|全新|翻新|二手|拆机|瑕疵|损坏|"
    r"(?<![A-Za-z0-9])[一二三四五六七八九十百0-9]{1,3}新|"
    r"真伪|正品|原装|原厂(?:件|备件|部件|配件|正品)|承诺|保证|保修|质保|退换|退款|退货|"
    r"修复|修好|修过|修成|维修|返修|返还|退回|故障|检测|测试(?:结果|正常|合格|通过)|"
    r"通过测试|正常|完好|功能状态|"
    r"以实物|来源|网页|免责声明|人工智能|AI生成|内部|待核实|不包好|不包用|"
    r"缺陷|无拆无修|无拆修|待修|已修|拆修|包好|包用|已测|未测|非全新|功能完美",
    re.I,
)
_EXCLUDED_EN = re.compile(
    r"(?<![a-z0-9])(?:genuine|authentic|new|used|refurbished|repaired|tested|working|broken|faulty|"
    r"defective|fully[ -]functional|for[ -]parts|original[ -](?:part|component|spare)s?|"
    r"warrant(?:y|ies)|refunds?|returns?)(?![a-z0-9])|https?://|www\.",
    re.I,
)


def customer_copy_excluded(value: str) -> bool:
    text = normalize("NFKC", value)
    compact = re.sub(r"[\W_]+", "", text)
    return bool(_EXCLUDED.search(text) or _EXCLUDED.search(compact) or _EXCLUDED_EN.search(text))


def validate_listing_title(value: str) -> str:
    if not isinstance(value, str) or any(category(c).startswith("C") for c in value):
        raise ValueError("商品标题缺失或含有不支持的字符")
    title = value.strip()
    if not 1 <= sum(map(_weight, title)) <= TITLE_MAX:
        raise ValueError("商品标题需为 1 至 60 个字符，中文按 2 个字符计算")
    if customer_copy_excluded(title):
        raise ValueError("商品标题只填写 PN、品牌、品类和规格，请去掉件况、承诺及来源说明")
    return title


def _weight(character: str) -> int:
    return 1 if character.isascii() else 2


def _unsupported(character: str) -> bool:
    return character not in "\n\t" and category(character) in {"Cc", "Cs", "Cf"}


def _normalize_lines(value: str) -> str:
    return value.replace("\r\n", "\n")


def validate_listing_description(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("缺少商品简介")
    content = _normalize_lines(value)
    if any(map(_unsupported, content)):
        raise ValueError("商品简介含有不支持的控制字符")
    content = content.strip()
    if not DESCRIPTION_MIN <= sum(map(_weight, content)) <= DESCRIPTION_MAX:
        raise ValueError("商品简介需为 5 至 5000 个字符，中文按 2 个字符计算")
    if customer_copy_excluded(content):
        raise ValueError("商品简介只填写型号和规格，请去掉件况、承诺及来源说明")
    return content


@dataclass(frozen=True)
class ListingCopy:
    title: str
    description: str
    structured: bool


def _fact(value: str) -> bool:
    return (
        bool(value.strip())
        and not re.search(
            r"(?:^|：)\s*(?:未知|不详|不明|其他|其它|暂无|待确认|N/?A|unknown|-)?$", value, re.I
        )
        and len(value) <= 100
        and not customer_copy_excluded(value)
        and not re.search(r"[。！？；\r\n]|[0-9]{11}", value)
        and not any(map(_unsupported, value))
    )


def standard_listing_copy(pn) -> ListingCopy:
    """只选取品牌、品类与白名单规格，避免整段复用 SKU 草稿及档案备注。"""
    number = pn.pn_display.strip()
    facts = [part.strip() for part in catalog_parts(pn) if _fact(part)]
    brand = (pn.brand or pn.manufacturer or "").strip()
    structured = any(part != brand for part in facts)
    pieces = list(dict.fromkeys([number, *facts]))
    title = number
    for part in pieces[1:]:
        candidate = f"{title} {part}"
        if sum(map(_weight, candidate)) > TITLE_MAX:
            break
        title = candidate
    description = " ".join(pieces) + "\n细节详聊。"
    return ListingCopy(title, description, structured)


def _manual_field(pn, sku, key: str, structured: bool) -> str | None:
    """None 表示取自动稿，空字符串保留人工清空的决定。"""
    revisions = pn.ai_field_revisions or {}
    value = getattr(sku, key).strip()
    if revisions.get(f"{sku.grade}_{key}") or (
        sku.desc_status == "confirmed" and (not structured or not value)
    ):
        return value
    return None


def legacy_listing_source(pn, sku, standard: ListingCopy) -> ListingCopy:
    """仅复现旧发布进程的版本计算输入，不能作为对客文案。"""

    def source(key: str, default: str) -> str:
        value = _manual_field(pn, sku, key, standard.structured)
        if value is None:
            return default
        if customer_copy_excluded(value):
            return default if standard.structured else ""
        return value

    return ListingCopy(
        source("title", standard.title),
        source("description", standard.description),
        standard.structured,
    )


def listing_draft(pn, sku, standard: ListingCopy) -> ListingCopy:
    """仅为本次上架补足文案，保留档案中的人工清空，不发布未经确认的 AI 草稿。"""
    number = pn.pn_display.strip()
    pn_description = number if sum(map(_weight, number)) >= DESCRIPTION_MIN else f"PN：{number}"

    def customer_field(key: str, default: str, fallback: str, validate) -> str:
        value = _manual_field(pn, sku, key, standard.structured)
        if value == "":
            return fallback
        candidates = []
        if value is not None:
            candidates.append(value)
        if standard.structured:
            candidates.append(default)
        for candidate in candidates:
            try:
                return validate(candidate)
            except ValueError:
                continue
        return fallback

    return ListingCopy(
        customer_field("title", standard.title, number, validate_listing_title),
        customer_field(
            "description", standard.description, pn_description, validate_listing_description
        ),
        standard.structured,
    )


def copy_blocked(draft: ListingCopy) -> str | None:
    try:
        validate_listing_title(draft.title)
        validate_listing_description(draft.description)
    except ValueError as error:
        return str(error)
    return None


def stored_listing_description(snapshot: dict) -> str | None:
    content = snapshot.get("content")
    if isinstance(content, str):
        return content
    title = snapshot.get("title")
    description = snapshot.get("description")
    if isinstance(title, str) and isinstance(description, str):
        # Already queued/published jobs used Python character counts and prefixed the title.
        return f"{title.strip()}\n{description.strip()}".strip()[:DESCRIPTION_MAX]
    return None


def relist_copy_blocked(saved: dict) -> str | None:
    """重上使用已确认快照，旧的件况标题或简介只能通过显式编辑替换。"""
    title, content = saved.get("title"), stored_listing_description(saved)
    if not isinstance(title, str) or not title or not content:
        return "原挂牌标题或简介缺失，请先核对店铺资料"
    try:
        validate_listing_title(title)
        validate_listing_description(content)
    except ValueError as error:
        return f"请先编辑原挂牌标题和简介。{error}"
    return None
