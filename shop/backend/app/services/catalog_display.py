"""从已确认商品字段派生中文短描述，不修改来源资料或推断未知参数。"""

import re

_CATEGORIES = {
    "gpu": "显卡",
    "graphics card": "显卡",
    "video card": "显卡",
    "cpu": "处理器",
    "processor": "处理器",
    "processors": "处理器",
    "memory": "内存",
    "ram": "内存",
    "server memory": "服务器内存",
    "hdd": "机械硬盘",
    "ssd": "固态硬盘",
    "hard drive": "硬盘",
    "disk": "硬盘",
    "nic": "网卡",
    "network card": "网卡",
    "network adapter": "网卡",
    "switch": "交换机",
    "power supply": "电源模块",
    "psu": "电源模块",
    "motherboard": "主板",
    "backplane": "背板",
    "transceiver": "光模块",
    "server": "服务器",
}
_PARAMETERS = (
    ("核数", ("核数", "核心数", "cores", "cpu_cores", "core_count", "number_of_cores"), "核"),
    ("容量", ("容量", "capacity", "memory_capacity", "storage_capacity"), ""),
    ("显存", ("显存", "显存容量", "vram", "video_memory", "gpu_memory"), ""),
    ("显存类型", ("显存类型", "vram_type"), ""),
    ("接口", ("接口", "interface", "硬盘接口", "storage_interface"), ""),
    ("插槽", ("插槽", "socket", "cpu_socket", "socket_type"), ""),
    ("线程数", ("线程数", "threads", "thread_count", "number_of_threads"), "线程"),
    ("内存代际", ("内存代际", "内存类型", "generation", "memory_type"), ""),
    ("主频", ("主频", "base_frequency", "base_clock"), ""),
    ("频率", ("频率", "frequency", "speed", "clock_speed"), ""),
    ("缓存", ("缓存", "cache", "cache_size", "l3_cache"), ""),
    ("转速", ("转速", "rpm", "rotational_speed"), ""),
    ("尺寸", ("尺寸", "form_factor"), ""),
    ("功率", ("功率", "power", "tdp"), ""),
    ("速率", ("速率", "data_rate", "transfer_rate"), ""),
    ("睿频", ("睿频", "turbo_frequency", "boost_clock"), ""),
)
_UNITS = {
    "inch": "英寸",
    "inches": "英寸",
    "in": "英寸",
    '"': "英寸",
    "″": "英寸",
    "rpm": "转/分",
    "r/min": "转/分",
}


def _key(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value.strip().lower())


def _category(value: str) -> str:
    if re.search(r"[\u4e00-\u9fff]", value):
        return value
    return _CATEGORIES.get(value.strip().lower(), "")


def catalog_parts(pn) -> list[str]:
    category = _category(pn.category_minor or "") or _category(pn.category_major or "")
    parts = [value for value in (pn.brand or pn.manufacturer, category) if value]
    specs = pn.specs if isinstance(pn.specs, dict) else {}
    normalized = {_key(str(key)): value for key, value in specs.items()}
    for label, keys, suffix in _PARAMETERS:
        value = next(
            (normalized[_key(key)] for key in keys if normalized.get(_key(key)) not in (None, "")),
            None,
        )
        if isinstance(value, dict):
            amount, unit = value.get("value"), value.get("unit", "")
            if not isinstance(amount, (str, int, float)) or isinstance(amount, bool):
                continue
            value = str(amount).strip()
            if isinstance(unit, str) and unit.strip():
                unit = unit.strip()
                translated = _UNITS.get(unit.lower(), unit)
                if value.lower().endswith(unit.lower()):
                    value = value[: -len(unit)].rstrip()
                if not value.endswith(translated):
                    separator = "" if re.search(r"[\u4e00-\u9fff]", translated) else " "
                    value = f"{value}{separator}{translated}"
        if value is None or isinstance(value, (list, bool)):
            continue
        text = str(value).strip()
        numeric_unit = re.fullmatch(
            r'(\d+(?:\.\d+)?)\s*(inches|inch|in|["″]|rpm|r/min)', text, re.I
        )
        if numeric_unit:
            text = f"{numeric_unit[1]}{_UNITS[numeric_unit[2].lower()]}"
        if suffix:
            number = re.fullmatch(
                r"(\d+)(?:\.0+)?\s*(?:cores?|threads?|核(?:心)?|线程)?", text, re.I
            )
            text = f"{int(number[1])}{suffix}" if number else f"{label}：{text}"
        elif label not in {"容量", "内存代际"}:
            if label == "转速" and re.fullmatch(r"\d+(?:\.\d+)?", text):
                text += "转/分"
            text = f"{label}：{text}"
        if text not in parts:
            parts.append(text)
    return parts


def display_summary(pn) -> str:
    summary = (pn.summary or "").strip()
    manual = getattr(pn, "manual_catalog", None) or {}
    source = (getattr(pn, "field_sources", None) or {}).get("summary", {})
    if "summary" in manual or source.get("source") == "manual":
        return summary  # 人工措辞与明确清空同样受保护，不由展示层重新补出。
    if re.search(r"[\u4e00-\u9fff]", summary):
        return summary
    parts = catalog_parts(pn)
    # 只有品牌不够构成商品描述；保留原文让用户仍能识别，等待后续资料补齐。
    if (
        not (_category(pn.category_minor or "") or _category(pn.category_major or ""))
        and len(parts) <= 1
    ):
        return summary
    return " · ".join(parts[:7])


def catalog_search_text(pn) -> str:
    text = " ".join(catalog_parts(pn))
    # “64 GB”与“64GB”都能包含匹配；不改变原始字段或料号后缀。
    compact = re.sub(r"(?<=\d)\s+(?=(?:[TGM]B|[GM]HZ|RPM|GBPS)\b)", "", text, flags=re.I)
    return f"{display_summary(pn)} {text} {compact}"
