"""维保单据与返件预览共用的文件上限和单号提取规则。"""

import re

MAX_PREVIEW_BYTES = 256 * 1024 * 1024
_WBDD_RE = re.compile(r"(WBDD-\d{8}-\d{4})")


def _clean(raw: str | None, pattern: re.Pattern) -> str | None:
    if not raw:
        return None
    match = pattern.search(raw)
    return match.group(1) if match else None
