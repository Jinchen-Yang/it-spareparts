"""按品类与单位提取商品信息；完整描述始终保留，连字符从不删除型号后缀。"""

import re

_PARSER_VERSION = 4
_OEMS = (
    ("H3C", r"(?<![A-Z0-9])H3C(?![A-Z0-9])|新华三|华三"),
    ("Huawei", r"HUAWEI|华为"),
    ("Dell", r"(?<![A-Z])DELL(?![A-Z])|戴尔"),
    ("HPE", r"(?<![A-Z])(?:HPE|HP)(?![A-Z])|惠普"),
    ("Lenovo", r"LENOVO|联想"),
    ("IBM", r"(?<![A-Z])IBM(?![A-Z])"),
    ("Inspur", r"INSPUR|浪潮"),
    ("Cisco", r"CISCO|思科"),
    ("ZTE", r"(?<![A-Z])ZTE(?![A-Z])|中兴"),
)
_MAKERS = (
    ("Samsung", r"SAMSUNG|三星"),
    ("SK hynix", r"HYNIX|海力士|海力斯|现代"),
    ("Micron", r"MICRON|美光"),
    ("Kingston", r"KINGSTON|金士顿"),
    ("Seagate", r"SEAGATE|希捷"),
    ("Western Digital", r"WESTERN\s*DIGITAL|西部数据|西数|(?<![A-Z])WD(?![A-Z])"),
    ("Toshiba", r"TOSHIBA|东芝"),
    ("HGST", r"HGST|日立"),
    ("Intel", r"INTEL|英特尔"),
    ("AMD", r"(?<![A-Z])AMD(?![A-Z])"),
)


def _matches(text, vocabulary):
    return [label for label, pattern in vocabulary if re.search(pattern, text, re.I)]


def _subject_text(raw: str) -> str:
    """限定分类证据到用途/兼容性修饰之前；原文另行完整保留。"""
    return re.split(
        r"(?:用于|适用于|兼容|支持|\bFOR\b|\bSUPPORT(?:ING|S)?\b|\bCOMPATIBLE\b)",
        raw,
        maxsplit=1,
        flags=re.I,
    )[0]


def _primary_component(raw: str) -> tuple[str, str] | None:
    """按首个部件主语定位；复合部件名在同位置胜过其中的接口/介质词。"""
    rules = (
        (
            "卡",
            "PCIe扩展卡",
            r"\bPCI[ -]?E(?:XPRESS)?\s+SWITCH\s+(?:BOARD|CARD)\b",
        ),
        (
            "卡",
            "存储扩展卡",
            r"(?:NVME\s+SSD|存储|硬盘|SSD|NVME|SAS)[^,，;；()]{0,80}?(?:扩展卡|扩展模块|\bEXPANDER\b)|\bEXPANDER\s+(?:MODULE|CARD)\b",
        ),
        (
            "主板",
            "背板",
            r"(?:NVME\s+)?(?:DISK|HDD|SSD|NVME)\s+(?:BACKPLANE|(?:BKPLN|BCKPLN)\b)|背板|\b(?:BACKPLANE|BKPLN|BCKPLN)\b",
        ),
        (
            "主板",
            "系统主板",
            r"(?:CPU|处理器|内存)主板|主板|\bMOTHER\s*BOARD\b|\b(?:SYSTEM|CPU|PROCESSOR|MEMORY)\s+BOARD\b",
        ),
        (
            "网络设备",
            "网卡",
            r"网卡|网络适配器|\bNIC\b|(?:\bETHERNET\b|\b\d+GBE\b)[^,，;；()]{0,100}?(?:\bADAPTER\b|\bCARD\b)|\bETH\..*?\bADAPT\b",
        ),
        (
            "网络设备",
            "交换机",
            r"交换机(?!电源|风扇)|\b(?:ETHERNET\s+)?SWITCH\b(?!\s+(?:POWER|PSU))",
        ),
        ("网络设备", "网络安全设备", r"防火墙|安全网关|异常流量清洗|\bFIREWALL\b"),
        (
            "电源",
            "电源模块",
            r"(?<!无)(?:电源模块|电源单元|电源供应器|开关电源)|\bPOWER\s+SUPPLY\b|\bPSU\b|(?:^|[-，,\s])电源(?:$|[-，,\s])|\d+(?:W|瓦)\s*电源",
        ),
        (
            "网络设备",
            "光模块",
            r"光模块|光收发器|\bTRANSCEIVER\b|\bXCVR\b|\b(?:SFP\+?|QSFP\+?|XFP)\b",
        ),
        ("内存", "服务器内存", r"内存|\bDDR[2345]\b|DDR[2345][\s-]|\b(?:[LRU]?DIMM|DRAM)\b"),
        ("硬盘", "硬盘", r"硬盘|固态|\b(?:HDD|SSD)\b"),
        ("处理器", "CPU", r"处理器|\b(?:CPU|XEON|EPYC)\b"),
    )
    matches = []
    for order, (major, minor, pattern) in enumerate(rules):
        match = re.search(pattern, raw, re.I)
        if match:
            matches.append((match.start(), order, major, minor))
    if not matches:
        return None
    _, _, major, minor = min(matches)
    if major == "硬盘" and re.search(r"固态|\bSSD\b", raw, re.I):
        minor = "固态硬盘"
    return major, minor


def parse_description(raw: str) -> dict:
    """无确定证据的值不填；同字段多值返回 conflicts，不擅自选最后一个。"""
    raw = raw.strip()
    fields, specs, conflicts = {}, {}, {}
    if not raw:
        return {"version": _PARSER_VERSION, "fields": {}, "unparsed": [], "conflicts": {}}
    fields["summary"] = raw

    def put(key, values, target=specs):
        values = list(dict.fromkeys(values))
        if len(values) == 1:
            target[key] = values[0]
        elif len(values) > 1:
            conflicts[key if target is fields else f"specs.{key}"] = values

    subject = _subject_text(raw)
    put("brand", _matches(subject, _OEMS), fields)
    put("manufacturer", _matches(subject, _MAKERS), fields)
    primary = _primary_component(subject)
    if primary:
        fields.update(category_major=primary[0], category_minor=primary[1])
    if fields.get("category_major") == "内存":
        put("内存代际", [x.upper() for x in re.findall(r"(?<!\w)(DDR[2345])(?!\d)", raw, re.I)])
        put("Rank", [x.upper() for x in re.findall(r"\b([1248]R[X×][248])\b", raw, re.I)])
        put("模组类型", [x.upper() for x in re.findall(r"\b([LRU]?DIMM)\b", raw, re.I)])
        put(
            "速度等级",
            [
                x.upper()
                for x in re.findall(r"DDR[2345][\s-]+(\d{3,5}[A-Z]*)(?=[-\s,，]|$)", raw, re.I)
            ],
        )
    elif fields.get("category_major") == "硬盘":
        put("接口", [x.upper() for x in re.findall(r"\b(SAS|SATA|NVME|U\.2)\b", raw, re.I)])
        rpm = [
            f"{int(float(x))} rpm" for x in re.findall(r"(?<!\d)(\d{4,5})\s*(?:RPM|转)", raw, re.I)
        ]
        rpm += [
            f"{int(float(x) * 1000)} rpm"
            for x in re.findall(r"(?<!\d)(7\.2|10|15)\s*K\b", raw, re.I)
        ]
        put("转速", rpm)
        put(
            "尺寸",
            [
                f"{x} 英寸"
                for x in re.findall(
                    r"(?<![A-Z0-9.])(2\.5|3\.5)(?![\d.])\s*(?:寸|英寸|INCH|IN\b|\")?", raw, re.I
                )
            ],
        )
    elif fields.get("category_major") == "处理器":
        put(
            "核数",
            [
                int(x)
                for x in re.findall(
                    r"(?<![A-Z0-9.])(\d{1,3})\s*(?:CORES?\b|核(?:心)?(?!显))", subject, re.I
                )
            ],
        )
        put(
            "线程数",
            [
                int(x)
                for x in re.findall(r"(?<![A-Z0-9.])(\d{1,4})\s*(?:THREADS?\b|线程)", subject, re.I)
            ],
        )
        caches = re.findall(
            r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(MB|KB)\s*(?:L3\s*)?(?:CACHE\b|缓存)",
            subject,
            re.I,
        ) + re.findall(r"(?:CACHE\b|缓存)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(MB|KB)\b", subject, re.I)
        caches += re.findall(r"\d+\s*CORES?\s*/\s*(\d+(?:\.\d+)?)\s*(MB|KB)(?=\s*/)", subject, re.I)
        put("缓存", [f"{value} {unit.upper()}" for value, unit in caches])
        for label, expression in (
            ("主频", r"(?:BASE\s*(?:CLOCK|FREQUENCY)?|主频|基准频率)"),
            (
                "睿频",
                r"(?:MAX\s*TURBO\s*(?:FREQUENCY)?|TURBO\s*(?:FREQUENCY)?|BOOST\s*(?:CLOCK)?|睿频|加速频率)",
            ),
        ):
            readings = re.findall(
                expression + r"\s*[:：-]?\s*(\d+(?:\.\d+)?)\s*(GHz|MHz)\b", subject, re.I
            )
            put(label, [f"{value} {unit.upper()}" for value, unit in readings])

    if fields.get("category_major") in {"内存", "硬盘"}:
        capacities = []
        for number, unit in re.findall(
            r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(TB|GB|MB|T|G)(?![A-Z0-9/])", raw, re.I
        ):
            unit = {"T": "TB", "G": "GB"}.get(unit.upper(), unit.upper())
            capacities.append(f"{number} {unit}")
        put("容量", capacities)
    put(
        "频率",
        [
            f"{number} {unit.upper()}"
            for number, unit in re.findall(
                r"(?<![\d.])(\d+(?:\.\d+)?)\s*(MHz|GHz|MT/s)\b", raw, re.I
            )
        ],
    )
    put(
        "功率",
        [
            f"{number} W"
            for number in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:W\b|瓦)", raw, re.I)
        ],
    )
    put(
        "速率",
        [
            f"{number} Gbps"
            for number in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*G(?:BPS|B/S|BIT/S)\b", raw, re.I)
        ],
    )
    put("波长", [f"{number} nm" for number in re.findall(r"(?<!\d)(\d{3,4})\s*NM\b", raw, re.I)])
    if specs:
        fields["specs"] = specs
    # 保留完整未结构化文本；不能按 '-' 切碎 DDR4-2666P-R 或产品型号。
    return {"version": _PARSER_VERSION, "fields": fields, "unparsed": [raw], "conflicts": conflicts}
