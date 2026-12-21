"""节点可独立验证，整个流程由 LangGraph 编排。"""

import asyncio
import re
from typing import Any, TypedDict
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph

from app.agents.contracts import (
    ResearchAdapter,
    ResearchBudgetExceeded,
    ResearchError,
    ResearchStopped,
    SearchResult,
)
from app.agents.manual_requests import check_outbound
from app.agents.relevance import product_image_url, product_page
from app.services.cloud_service import CloudPaused
from app.xgj.listing_description import COPY_REJECTION, customer_copy_excluded

DISCOVERY_BUDGET_SECONDS = 60
SKU_COPY_FIELDS = {"good_title", "good_description", "bad_title", "bad_description"}
_PHYSICAL_CLAIM = re.compile(
    r"原装|原厂(?:件|备件|部件|配件|正品)|正品|全新|"
    r"[几一二三四五六七八九十百\d]+(?:[.点][五\d]+)?成新|"
    r"(?<![\dA-Za-z])\d{1,2}(?:\.\d)?新|通过(?:了)?(?:检测|测试)|"
    r"(?:检测|测试)(?:结果|结论)?(?:均已|均为|全部|均|已|为)?(?:通过|合格|正常)|"
    r"(?:功能|运行|工作|性能)(?:均|完全|一切)?正常|"
    r"功能完好|完好无损|无故障|\b(?:genuine|authentic|brand[ -]new|like[ -]new)\b|"
    r"\boriginal[ -](?:part|component|spare)s?\b|"
    r"\b(?:fully[ -]functional|tested[ -](?:working|passed))\b",
    re.I,
)
_CLAIM_NEGATION = re.compile(r"(?:是否|不保证|不承诺|无法确认|无法保证|不能保证|不能确认)\s*$")
_CLAIM_UNCONFIRMED = re.compile(r"\s*(?:与否)?(?:待确认|待核实|需确认|需核实|尚未确认|无法确认)")


def physical_item_claim(value: str) -> bool:
    # 型号网页只能证明规格，不能证明库存中这一件的真伪、成色或检测结果。
    # 只放行紧邻该措辞的明确未知/不承诺，确定否定同样是未经核实的实物结论。
    # 不能用前一句的免责声明掩盖后一句承诺。
    for match in _PHYSICAL_CLAIM.finditer(value):
        if _CLAIM_NEGATION.search(value[: match.start()]):
            continue
        if _CLAIM_UNCONFIRMED.match(value[match.end() :]):
            continue
        return True
    return False


class ResearchState(TypedDict, total=False):
    capabilities: list[str]
    pn: str
    threshold: float
    search: dict[str, Any]
    analysis: dict[str, Any]
    discovery: list[dict[str, Any]]
    references: list[dict[str, Any]]
    fields: list[dict[str, Any]]
    images: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    tokens: int


def append_step(state: ResearchState, node: str, output: Any) -> list[dict[str, Any]]:
    inputs = {
        "search": {"pn": state.get("pn")},
        "discover_images": {
            "sources": [item["url"] for item in state.get("search", {}).get("evidence", [])]
        },
        "classify": {
            "pn": state.get("pn"),
            "evidence": state.get("search", {}).get("evidence", []),
        },
        "reference": {
            "sources": [item["url"] for item in state.get("search", {}).get("evidence", [])]
        },
        "summarize": {"fields": state.get("analysis", {}).get("fields", [])},
        "find_images": {"images": state.get("analysis", {}).get("images", [])},
        "score": {
            "threshold": state.get("threshold"),
            "fields": state.get("fields", []),
            "images": state.get("images", []),
        },
    }.get(node, {})
    return [*state.get("steps", []), {"node": node, "input": inputs, "output": output}]


class ResearchNodes:
    def __init__(self, adapter: ResearchAdapter, discoverer=None):
        self.adapter = adapter
        self.discoverer = discoverer

    async def search(self, state: ResearchState) -> dict:
        check_outbound()
        result = await self.adapter.search(state["pn"])
        data = result.model_dump(mode="json")
        return {
            "search": data,
            "tokens": result.tokens,
            "steps": append_step(state, "search", data),
        }

    async def discover_images(self, state: ResearchState) -> dict:
        if "images" not in state.get("capabilities", ["text", "images"]):
            return {"discovery": [], "steps": append_step(state, "discover_images", [])}
        semaphore = asyncio.Semaphore(3)

        async def discover(entry):
            try:
                if self.discoverer is None:
                    return {
                        "source_url": entry["url"],
                        "images": [],
                        "error": "云端网页候选发现尚未配置",
                    }
                async with semaphore:
                    check_outbound("images")
                    images = await self.discoverer.discover_images(entry["url"])
                # 这里只接受云端实际提取的 URL，后面模型输出必须再与此集合求交。
                return {
                    "source_url": entry["url"],
                    "images": [url for url in images if product_image_url(url)][:20],
                }
            except (CloudPaused, ResearchBudgetExceeded, ResearchStopped):
                raise
            except Exception as error:
                message = (
                    str(error)
                    if isinstance(error, ResearchError)
                    else f"来源网页未取到图片（{type(error).__name__}）"
                )
                return {"source_url": entry["url"], "images": [], "error": message}

        entries = state["search"]["evidence"]
        pages = [entry for entry in entries if product_page(entry["url"])][:10]
        tasks = [asyncio.create_task(discover(entry)) for entry in pages]
        try:
            completed = (
                (await asyncio.wait(tasks, timeout=DISCOVERY_BUDGET_SECONDS))[0] if tasks else set()
            )
            results = [
                task.result()
                if task in completed
                else {
                    "source_url": entry["url"],
                    "images": [],
                    "error": "图片发现排队或读取超过节点时间预算，已停止等待；文字补全继续",
                    "error_code": "discovery_budget_exhausted",
                }
                for entry, task in zip(pages, tasks, strict=True)
            ]
        finally:
            # 包括排队中的调用；外层取消仍向上传播，不能遗留等待任务继续耗用云端。
            # 已开始的同步云调用由共享执行器继续持槽，完成后才释放。
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        discovered = {item["source_url"]: item["images"] for item in results}
        evidence = [{**entry, "image_urls": discovered.get(entry["url"], [])} for entry in entries]
        return {
            "search": {**state["search"], "evidence": evidence},
            "discovery": results,
            "steps": append_step(state, "discover_images", results),
        }

    async def classify(self, state: ResearchState) -> dict:
        check_outbound()
        evidence = SearchResult.model_validate(state["search"]).evidence
        if not evidence:
            raise ResearchError("检索来源未包含可追溯的对应商品页面，未调用资料补全")
        # 没有证据时不让模型凭参数记忆编造产品资料。
        result = await self.adapter.analyze(state["pn"], evidence)
        data = result.model_dump(mode="json")
        return {
            "analysis": data,
            "tokens": state.get("tokens", 0) + result.tokens,
            "steps": append_step(state, "classify", data),
        }

    def reference(self, state: ResearchState) -> dict:
        evidence = state["search"]["evidence"]
        # 闲鱼参考是可选信息，拿不到不阻塞厂商资料与补全。
        references = [
            entry
            for entry in evidence
            if (urlsplit(entry["url"]).hostname or "").lower()
            in {"www.goofish.com", "goofish.com", "2.taobao.com"}
        ]
        return {"references": references, "steps": append_step(state, "reference", references)}

    def summarize(self, state: ResearchState) -> dict:
        fields = (
            state["analysis"]["fields"]
            if "text" in state.get("capabilities", ["text", "images"])
            else []
        )
        return {"fields": fields, "steps": append_step(state, "summarize", fields)}

    def find_images(self, state: ResearchState) -> dict:
        if "images" not in state.get("capabilities", ["text", "images"]):
            return {"images": [], "steps": append_step(state, "find_images", [])}
        allowed = {
            (url, entry["url"])
            for entry in state["search"]["evidence"]
            for url in entry.get("image_urls", [])
        }
        seen: set[str] = set()
        images = []
        for item in sorted(state["analysis"]["images"], key=lambda item: -item["confidence"]):
            if (
                item["confidence"] > 0
                and item["url"] not in seen
                and (item["url"], item["source_url"]) in allowed
                and product_page(item["source_url"])
                and product_image_url(item["url"])
            ):
                seen.add(item["url"])
                images.append(item)
        # 未被模型明确识别为商品图的网页资源不进入抓取队列，避免用站标填满预算。
        images = images[:20]
        return {"images": images, "steps": append_step(state, "find_images", images)}

    def score(self, state: ResearchState) -> dict:
        evidence_urls = {item["url"] for item in state["search"]["evidence"]}
        fields = []
        for item in state["fields"]:
            # 只按本字段实际引用评分，其他未被引用的网页不能抵消来源降分。
            marketplace_only = bool(item["source_urls"]) and all(
                (urlsplit(url).hostname or "").lower()
                in {"www.goofish.com", "goofish.com", "2.taobao.com"}
                for url in item["source_urls"]
            )
            cited = (
                bool(item["source_urls"])
                and set(item["source_urls"]) <= evidence_urls
                and all(product_page(url) for url in item["source_urls"])
            )
            confidence = round(max(0, item["confidence"] - (0.1 if marketplace_only else 0)), 10)
            sku_copy = item["field"] in SKU_COPY_FIELDS
            sales_policy = sku_copy and bool(
                re.search(
                    r"保修|质保|退换|退款|退货|\bwarrant(?:y|ies)\b|\brefunds?\b|\breturns?\b",
                    str(item["value"]),
                    re.I,
                )
            )
            physical_claim = sku_copy and physical_item_claim(str(item["value"]))
            # 这两组字段是同一 PN 的销售文案。明确写反件况时保留候选供复核。
            wrong_grade = sku_copy and not physical_claim and (
                ("坏件" if item["field"].startswith("good_") else "好件") in str(item["value"])
            )
            non_neutral = (
                sku_copy
                and not (sales_policy or physical_claim or wrong_grade)
                and customer_copy_excluded(str(item["value"]))
            )
            fields.append(
                {
                    **item,
                    "model_confidence": item["confidence"],
                    "confidence": confidence,
                    "adjustments": (["仅闲鱼来源减 0.1"] if marketplace_only else [])
                    + (["包含未授权售后政策"] if sales_policy else [])
                    + (["文案件况与目标 SKU 不符"] if wrong_grade else [])
                    + ([COPY_REJECTION] if non_neutral else [])
                    + (["包含未经实物核验的真伪、成色或检测承诺"] if physical_claim else []),
                    "eligible": cited
                    and bool(item["value"])
                    and not sales_policy
                    and not physical_claim
                    and not wrong_grade
                    and not non_neutral
                    and confidence > max(0.7, state["threshold"]),
                }
            )
        images = [
            {
                **item,
                "eligible": item["source_url"] in evidence_urls
                and item["confidence"] > max(0.7, state["threshold"])
                and not item["has_foreign_watermark"],
            }
            for item in state["images"]
        ]
        output = {"fields": fields, "images": images}
        return {**output, "steps": append_step(state, "score", output)}


def build_graph(adapter: ResearchAdapter, discoverer=None, *, start_at="search"):
    nodes = ResearchNodes(adapter, discoverer)
    graph = StateGraph(ResearchState)
    order = [
        "search",
        "discover_images",
        "classify",
        "reference",
        "summarize",
        "find_images",
        "score",
    ]
    for name in order:
        graph.add_node(name, getattr(nodes, name))
    if start_at not in order:
        raise ValueError("Unknown research checkpoint")
    graph.add_edge(START, start_at)
    for before, after in zip(order, order[1:]):
        graph.add_edge(before, after)
    graph.add_edge(order[-1], END)
    return graph.compile()
