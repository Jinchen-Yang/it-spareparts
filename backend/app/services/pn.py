"""PN 归一只统一连字符、空白和大小写，不删除内部空格或拆后缀。"""

import re

HYPHENS = str.maketrans(
    {char: "-" for char in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"}
)
IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|webp)\Z", re.IGNORECASE)


def normalize_pn(raw: str | None) -> str:
    return re.sub(
        r"\s+", " ", (raw or "").translate(HYPHENS).replace("\u00a0", " ").strip()
    ).upper()


def pn_from_filename(filename: str) -> tuple[str, str]:
    """只去除最后一个已知图片扩展名，保留编号、固件后缀和内部空格。"""
    raw_pn = IMAGE_EXTENSION.sub("", filename)
    return raw_pn, normalize_pn(raw_pn)
