"""Shop-specific listing copy with compatibility for existing task snapshots."""

from unicodedata import category

DESCRIPTION_MAX = 5000


def _weight(character: str) -> int:
    return 1 if character.isascii() else 2


def _unsupported(character: str) -> bool:
    return character not in "\n\t" and category(character) in {"Cc", "Cs"}


def _normalize_lines(value: str) -> str:
    return value.replace("\r\n", "\n")


def validate_listing_description(value: str) -> str:
    content = _normalize_lines(value)
    if any(map(_unsupported, content)):
        raise ValueError("商品简介含有不支持的控制字符")
    content = content.strip()
    if not 5 <= sum(map(_weight, content)) <= DESCRIPTION_MAX:
        raise ValueError("商品简介需为 5 至 5000 个字符，中文按 2 个字符计算")
    return content


def default_listing_description(quality: str, pn: str, description: str) -> str:
    content = "".join(
        character
        for character in _normalize_lines(f"{quality} · {pn}\n{description}")
        if not _unsupported(character)
    ).strip()
    weight = 0
    for index, character in enumerate(content):
        weight += _weight(character)
        if weight > DESCRIPTION_MAX:
            return content[:index].rstrip()
    return content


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
