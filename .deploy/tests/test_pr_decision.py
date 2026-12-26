"""Exercise the PR decision check exactly as embedded in the CI workflow."""
import json
import os
from pathlib import Path
import re
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]


class TestPRDecision(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = ROOT / ".github/workflows/ci.yml"
        step = workflow.read_text(encoding="utf-8").split(
            "- name: 校验 PR 描述中的决策行", 1
        )[1].split("\n      - ", 1)[0]
        script = step.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        cls.check = compile(dedent(script), str(workflow), "exec")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.event = Path(folder.name) / "event.json"

    def accepts(self, body):
        self.event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
        with patch.dict(os.environ, GITHUB_EVENT_PATH=str(self.event)):
            try:
                exec(self.check, {"__name__": "__main__"})
            except SystemExit as exc:
                self.assertIn("决策", str(exc))
                return False
        return True

    def test_short_ids_match_decision_headings_exactly(self):
        # D-01 … D-17 are second-level headings. The D-44 title starts with D-44/D-41/D-39补.
        heading = re.compile(r"^#{1,6}[ \t]+(D-[0-9]{2})(?=[ \t/]|$)", re.MULTILINE)
        registered = {
            decision
            for doc in (ROOT / "docs/decisions").glob("*.md")
            for decision in heading.findall(doc.read_text(encoding="utf-8-sig"))
        }
        self.assertEqual(len(registered), 35)
        accepted = {
            f"D-{number:02d}" for number in range(100)
            if self.accepts(f"决策: D-{number:02d}")
        }
        self.assertSetEqual(accepted, registered)

    def test_original_formats_and_mixed_decision_lists(self):
        for body in (
            "决策: 无\n",
            "决策: D-0012",
            "决策: D-9999",
            "正文\r\n  决策：D-0045、D-0072  \r\n",
            "决策: D-12 D-44",
            # The two short IDs have different meanings from their four-digit counterparts.
            "决策：D-25，D-0025、D-42, D-0042",
        ):
            with self.subTest(body=body):
                self.assertTrue(self.accepts(body))

    def test_rejects_missing_malformed_and_unregistered_ids(self):
        for body in (
            None, "", "非决策: 无", "决策: D-NNNN", "决策: 无 $(test)",
            "决策: D-1", "决策: D-025", "决策: D-00025", "决策: D-２５",
            "决策: D-25补", "决策: D-42、", "决策: D-25 无",
            "决策: D-18, D-0082", "决策: D-25、D-29", "决策: D-0042 D-99",
        ):
            with self.subTest(body=body):
                self.assertFalse(self.accepts(body))


if __name__ == "__main__":
    unittest.main()
