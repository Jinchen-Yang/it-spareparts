"""官方挂牌回执分类。读取、领取、写回和人工核对共用，分类时不修改证据。"""

import re
from enum import Enum, auto


class ReceiptState(Enum):
    NORMAL = auto()
    REVIEW = auto()
    DAMAGED = auto()


WAIT_PHASES = frozenset({
    "wait_publish", "wait_relist_edit", "wait_update", "wait_description", "wait_delist",
})
_PUBLISH_MODES = {
    "creating": ("create",),
    "ready_to_publish": ("create", "relist"),
    "wait_publish": ("create", "relist"),
    "wait_relist_edit": ("relist",),
    "wait_update": ("update", "reduce"),
    "wait_description": ("description",),
}


def _valid_checkpoint(job, result: dict) -> bool:
    phase = result["phase"]
    if not isinstance(phase, str):
        return False
    if phase == "wait_delist":
        if job.action != "delist":
            return False
    elif job.action != "publish" or job.request.get("mode") not in _PUBLISH_MODES.get(phase, ()):
        return False

    # 创建前尚未分配平台 ID。人工核实为草稿、下架或在售后，仍保留原创建阶段。
    product = result.get("external_listing_id")
    if phase == "creating":
        if product is None:
            return True
        if job.status not in ("failed", "done") or result.get("review_outcome") not in (
            "draft", "offline", "published",
        ):
            return False
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(product)):
        return False
    original = job.request.get("product_id")
    if original is not None and str(original) != str(product):
        return False
    if "expected" in result:
        fields = result["expected"]
        if (
            phase != "wait_update"
            or not isinstance(fields, dict)
            or not fields
            or not fields.keys() <= {"stock", "price"}
            or any(type(value) is not int or value <= 0 for value in fields.values())
        ):
            return False
    if "previous_images" in result:
        images = result["previous_images"]
        if phase != "wait_description" or not isinstance(images, list) or not all(
            isinstance(url, str) and url for url in images
        ):
            return False
    return True


def classify(job) -> ReceiptState:
    result = job.result
    if not isinstance(result, dict) or "invalid_result" in result:
        return ReceiptState.DAMAGED
    for name in ("needs_review", "dead_letter"):
        if name in result and type(result[name]) is not bool:
            return ReceiptState.DAMAGED
    for name in ("polls", "content_polls"):
        if name in result and (type(result[name]) is not int or result[name] < 0):
            return ReceiptState.DAMAGED
    if "phase" in result:
        if not _valid_checkpoint(job, result):
            return ReceiptState.DAMAGED
    elif result and job.status != "done":
        # 远端操作前的本地失败可以只有标记。新任务的空对象及成功终态不要求阶段。
        local_failure = (
            job.status == "failed"
            and result.get("needs_review") is False
            and result.keys() <= {"dead_letter", "needs_review"}
        )
        if not local_failure:
            return ReceiptState.DAMAGED
    if job.status in ("queued", "running") and (
        result.get("dead_letter") or "review_outcome" in result
    ):
        return ReceiptState.DAMAGED
    if result.get("needs_review"):
        # 旧版曾将带核对结论的异常回执隔离成待核对，不能再次确认这类矛盾记录。
        if "review_outcome" in result:
            return ReceiptState.DAMAGED
        return ReceiptState.REVIEW
    if job.status == "failed" and "phase" in result and "needs_review" not in result:
        return ReceiptState.DAMAGED
    return ReceiptState.NORMAL


def requires_review(job) -> bool:
    return classify(job) is not ReceiptState.NORMAL


def write_pending(job) -> bool:
    if requires_review(job):
        return True
    phase = job.result.get("phase")
    return phase == "creating" or phase in WAIT_PHASES
