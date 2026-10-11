from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.catalog import refresh_search_text
from app.services.catalog_display import catalog_search_text, display_summary
from app.services.description_parser import parse_description


def product(**values):
    return SimpleNamespace(
        **{
            "summary": "",
            "brand": "",
            "manufacturer": "",
            "category_major": "",
            "category_minor": "",
            "specs": {},
            **values,
        }
    )


def test_cpu_core_thread_cache_and_clock_have_explicit_units():
    parsed = parse_description(
        "AMD EPYC DEMO-CPU 32Cores 64Threads 256MB Cache Base 2.2GHz Turbo 3.4GHz"
    )
    specs = parsed["fields"]["specs"]
    assert specs["核数"] == 32 and specs["线程数"] == 64
    assert specs["缓存"] == "256 MB"
    assert specs["主频"] == "2.2 GHZ" and specs["睿频"] == "3.4 GHZ"
    assert "频率" not in specs
    assert parsed["conflicts"]["specs.频率"] == ["2.2 GHZ", "3.4 GHZ"]


def test_cpu_numbers_and_compatibility_are_not_guessed_as_core_counts():
    parsed = parse_description("CPU DEMO-32 64GB 256MB for 96Cores server")
    specs = parsed["fields"].get("specs", {})
    assert not {"核数", "线程数", "缓存"} & specs.keys()
    assert "核数" not in parse_description("电源模块 for 32Cores CPU")["fields"].get("specs", {})
    conflict = parse_description("处理器 32核 64核")
    assert conflict["conflicts"]["specs.核数"] == [32, 64]
    assert "核数" not in conflict["fields"].get("specs", {})


def test_cpu_chinese_parameters_and_summary_preserve_source_values():
    parsed = parse_description("处理器 24核心 48线程 缓存：128MB 主频：2.4GHz")
    assert parsed["fields"]["specs"]["核数"] == 24
    assert parsed["fields"]["specs"]["线程数"] == 48
    assert parsed["fields"]["specs"]["缓存"] == "128 MB"
    assert parsed["fields"]["specs"]["主频"] == "2.4 GHZ"


def test_english_catalog_displays_readable_cores_and_interface_without_source_mutation():
    pn = product(
        summary="AMD server processor",
        manufacturer="AMD",
        category_major="CPU",
        specs={"cores": 32, "threads": "64Threads", "base_frequency": "2.2GHz"},
    )
    before = deepcopy(vars(pn))
    assert display_summary(pn) == "AMD · 处理器 · 32核 · 64线程 · 主频：2.2GHz"
    assert vars(pn) == before
    disk = product(
        summary="Enterprise hard drive",
        brand="HPE",
        category_major="HDD",
        specs={"capacity": "600 GB", "interface": "SAS"},
    )
    assert display_summary(disk) == "HPE · 机械硬盘 · 600 GB · 接口：SAS"


def test_existing_chinese_and_unknown_catalog_text_are_not_replaced_or_guessed():
    chinese = product(summary="三星 32GB 服务器内存", category_major="memory")
    assert display_summary(chinese) == chinese.summary
    unknown = product(summary="Unknown component DEMO32", brand="Example")
    assert display_summary(unknown) == unknown.summary


@pytest.mark.parametrize("summary", ["", "Operator chosen wording"])
def test_manual_summary_and_explicit_clear_are_preserved_in_display(summary):
    pn = product(
        summary=summary,
        category_major="CPU",
        specs={"cores": 32},
        manual_catalog={"summary": summary},
    )
    assert display_summary(pn) == summary
    assert "32核" in catalog_search_text(pn)  # 其他有效参数依旧可以独立检索。


def test_search_projection_is_stable_across_json_key_orders():
    pn = product(
        pn_norm="DEMO",
        pn_display="DEMO",
        ordered_pns=[],
        excel_descriptions=[],
        specs={"容量": {"value": 64, "unit": "GB"}, "接口": "SAS"},
    )
    refresh_search_text(pn)
    original = pn.search_text
    pn.specs = {"接口": "SAS", "容量": {"unit": "GB", "value": 64}}
    refresh_search_text(pn)
    assert pn.search_text == original


def test_chinese_search_includes_unit_objects_and_compact_capacity():
    pn = product(
        summary="中文原始描述",
        category_major="CPU",
        specs={
            "cores": {"value": 32, "unit": "cores"},
            "capacity": {"value": 64, "unit": "GB"},
            "interface": "SAS",
        },
        pn_norm="DEMO",
        pn_display="DEMO",
        ordered_pns=[],
        excel_descriptions=[],
    )
    refresh_search_text(pn)
    assert "32核" in pn.search_text and "64GB" in pn.search_text
    assert "接口：SAS" in pn.search_text


def test_cpu_template_tuple_distinguishes_cache_from_memory():
    parsed = parse_description("H3C DEMO-CPU (2.6GHz/32Cores/48MB/240W) CPU Module")
    assert parsed["fields"]["specs"]["核数"] == 32
    assert parsed["fields"]["specs"]["缓存"] == "48 MB"


@pytest.mark.parametrize(
    "key,value",
    [
        ("cpu_cores", 32.0),
        ("cpuCores", "32.0 cores"),
        ("core_count", {"value": 32.0, "unit": "cores"}),
        ("核心数", "32.00核"),
    ],
)
def test_frontend_core_aliases_and_integer_floats_are_searchable_in_chinese(key, value):
    pn = product(category_major="CPU", specs={key: value})
    before = deepcopy(vars(pn))
    assert display_summary(pn) == "处理器 · 32核"
    assert "32核" in catalog_search_text(pn)
    assert vars(pn) == before
    assert "32核" not in display_summary(product(category_major="CPU", specs={key: 32.5}))


@pytest.mark.parametrize(
    "size,rpm",
    [
        ({"value": 2.5, "unit": "inch"}, {"value": 10000, "unit": "rpm"}),
        ("2.5 in", "10000 r/min"),
        ({"value": "2.5 inch", "unit": "inch"}, 10000),
    ],
)
def test_displayed_chinese_dimensions_and_rpm_are_searchable(size, rpm):
    pn = product(category_major="HDD", specs={"form_factor": size, "rpm": rpm})
    before = deepcopy(vars(pn))
    assert "2.5英寸" in display_summary(pn) and "10000转/分" in display_summary(pn)
    assert "2.5英寸" in catalog_search_text(pn) and "10000转/分" in catalog_search_text(pn)
    assert vars(pn) == before


def test_primary_interface_and_socket_survive_short_summary_limit():
    pn = product(
        brand="Example",
        category_major="CPU",
        specs={
            "cores": 32,
            "threads": 64,
            "capacity": "64 GB",
            "generation": "DDR4",
            "base_frequency": "2 GHz",
            "frequency": "3 GHz",
            "interface": "PCIe",
            "socket": "SP3",
            "cache": "64 MB",
        },
    )
    assert "接口：PCIe" in display_summary(pn)
    assert "插槽：SP3" in display_summary(pn)
