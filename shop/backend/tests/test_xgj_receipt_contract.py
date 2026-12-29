"""回执分类只依赖任务快照。正常重试、回读、拒绝和成功不得误隔离。"""

import unittest
from types import SimpleNamespace

from app.xgj.publish_receipts import ReceiptState, classify, write_pending


def task(result, *, status="running", mode="create", action="publish"):
    request = {"mode": mode, "product_id": None if mode == "create" else "43"}
    return SimpleNamespace(result=result, status=status, request=request, action=action)


class ReceiptContract(unittest.TestCase):
    def test_valid_checkpoints_and_uncertain_writes(self):
        for mode, phase, extra in (
            ("create", "creating", {}),
            ("create", "ready_to_publish", {"content_polls": 2}),
            ("create", "wait_publish", {"polls": 0}),
            ("relist", "wait_relist_edit", {}),
            ("relist", "ready_to_publish", {}),
            ("relist", "wait_publish", {}),
            ("update", "wait_update", {"expected": {"price": 100}}),
            ("reduce", "wait_update", {"expected": {"stock": 1}}),
            ("description", "wait_description", {"previous_images": ["image"]}),
            (None, "wait_delist", {}),
        ):
            with self.subTest(mode=mode, phase=phase):
                result = {"phase": phase, **extra}
                if phase != "creating":
                    result["external_listing_id"] = "43"
                job = task(result, mode=mode, action="publish" if mode else "delist")
                self.assertEqual(classify(job), ReceiptState.NORMAL)
                self.assertEqual(write_pending(job), phase != "ready_to_publish")
                job.status = "failed"
                job.result["needs_review"] = True
                self.assertEqual(classify(job), ReceiptState.REVIEW)
                job.result["needs_review"] = False
                self.assertEqual(classify(job), ReceiptState.NORMAL)

    def test_incomplete_or_malformed_result_is_never_a_resumable_job(self):
        for result in (
            None,
            1,
            ["legacy"],
            {"phase": None},
            {"phase": ["creating"]},
            {"phase": {"name": "wait_publish"}},
            {"phase": "wait_unknown", "external_listing_id": "43"},
            {"phase": "wait_publish"},
            {"phase": "ready_to_publish", "external_listing_id": True},
            {"phase": "wait_publish", "external_listing_id": "43", "polls": -1},
            {"phase": "wait_description", "external_listing_id": "43"},
            {"phase": "wait_publish", "external_listing_id": "43", "expected": {}},
            {"invalid_result": ["bad"], "needs_review": False},
            {"phase": "creating", "needs_review": "false"},
            {"phase": "creating", "needs_review": True, "review_outcome": "not_created"},
        ):
            for status in ("queued", "running", "failed"):
                with self.subTest(result=result, status=status):
                    job = task(result, status=status)
                    self.assertEqual(classify(job), ReceiptState.DAMAGED)
                    self.assertTrue(write_pending(job))

    def test_valid_initial_and_final_receipts(self):
        for status, result in (
            ("queued", {}),
            ("running", {}),
            ("failed", {"needs_review": False}),
            ("failed", {"needs_review": False, "dead_letter": True}),
            ("done", {"external_listing_id": "43", "item_id": "79"}),
            (
                "failed",
                {"phase": "creating", "needs_review": False, "review_outcome": "not_created"},
            ),
            (
                "failed",
                {
                    "phase": "creating",
                    "needs_review": False,
                    "external_listing_id": "43",
                    "review_outcome": "draft",
                },
            ),
        ):
            with self.subTest(status=status, result=result):
                self.assertEqual(classify(task(result, status=status)), ReceiptState.NORMAL)
