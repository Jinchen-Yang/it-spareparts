"""PN 归一只统一连字符、空白和大小写，不删除内部空格或拆后缀。"""

import re

HYPHENS = str.maketrans(
    {char: "-" for char in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"}
)


def normalize_pn(raw: str | None) -> str:
    return re.sub(
        r"\s+", " ", (raw or "").translate(HYPHENS).replace("\u00a0", " ").strip()
    ).upper()
