"""Exercise the PR decision check exactly as embedded in the CI workflow."""
from contextlib import chdir
import json
import os
from pathlib import Path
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

    def accepts(self, body, *, checkout=ROOT):
        self.event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
        with chdir(checkout), patch.dict(os.environ, GITHUB_EVENT_PATH=str(self.event)):
            try:
                exec(self.check, {"__name__": "__main__"})
            except SystemExit as exc:
                self.assertIn("决策", str(exc))
                return False
        return True

    def test_short_ids_match_decision_headings_exactly(self):
        # D-01 … D-17 are second-level headings. The D-44 title starts with D-44/D-41/D-39补.
        registered = {
            f"D-{n:02d}" for n in range(100)
            if 1 <= n <= 17 or 25 <= n <= 28 or 31 <= n <= 44
        }
        accepted = {
            f"D-{number:02d}" for number in range(100)
            if self.accepts(f"决策: D-{number:02d}")
        }
        self.assertSetEqual(accepted, registered)

    def test_one_declaration_with_none_or_registered_ids(self):
        for body in (
            "决策: 无\n",
            "决策: D-0084",
            "决策: D-0081、D-0082",
            "正文\r\n  决策：D-0045、D-0072  \r\n",
            "决策: D-12 D-44",
            # The two short IDs have different meanings from their four-digit counterparts.
            "决策：D-25，D-0025、D-42, D-0042",
        ):
            with self.subTest(body=body):
                self.assertTrue(self.accepts(body))

    def test_rejects_multiple_declarations_even_if_one_is_valid(self):
        for body in (
            "决策: 无\n决策: 无",
            "决策: D-0081\n说明\n决策: D-0082",
            "决策: 无\r\n  决策：D-0084  \r\n",
            "决策: D-9999\n决策: 无",
            "决策: D-0084\n决策: D-NNNN",
            "决策：\n决策: D-0084",
            "决策: 无\n\n- 决策：D-9999",
            "1. 决策: D-0082\n决策: D-0081",
            "决策: 无\n> **决策**：D-0083",
            "决策: D-0081\n## 决策: 无",
            "决策: 无\n- [x] **决策：** D-9999",
            "决策: 无\n- [决策](#规则)：D-9999",
        ):
            with self.subTest(body=body):
                self.assertFalse(self.accepts(body))

    def test_candidate_headings_register_ids_but_references_do_not(self):
        checkout = self.event.parent
        docs = checkout / "docs/decisions"
        docs.mkdir(parents=True)
        (docs / "9875-existing.md").write_text(
            "# D-42 历史决策\n正文引用 D-9876\n## 关联 D-9877\n"
            "```markdown\n# D-9878 示例\n```\n<!--\n# D-9879 草稿\n-->\n"
            "# D-18 不应新增短号\n", encoding="utf-8"
        )
        self.assertTrue(self.accepts("决策: D-42", checkout=checkout))
        for decision in ("D-18", "D-25", "D-0042", "D-9875", "D-9876", "D-9877", "D-9878", "D-9879"):
            with self.subTest(decision=decision):
                self.assertFalse(self.accepts(f"决策: {decision}", checkout=checkout))

        for decision in ("D-0012", "D-9999", "D-9876"):
            with self.subTest(decision=decision):
                # The real repository may register any four-digit ID later.
                self.assertFalse(self.accepts(f"决策: D-42、{decision}", checkout=checkout))
                (docs / f"{decision}.md").write_text(
                    f"# {decision} 本次新增决策\n", encoding="utf-8"
                )
                self.assertTrue(self.accepts(f"决策: D-42、{decision}", checkout=checkout))

    def test_rejects_missing_malformed_and_unregistered_ids(self):
        for body in (
            None, "", "非决策: 无", "决策: D-NNNN", "决策: 无 $(test)", "- 决策: 无",
            "决策: D-1", "决策: D-025", "决策: D-00025", "决策: D-２５",
            "决策: D-25补", "决策: D-42、", "决策: D-25 无",
            "决策: D-18, D-0082", "决策: D-25、D-29", "决策: D-0042 D-99",
        ):
            with self.subTest(body=body):
                self.assertFalse(self.accepts(body))


if __name__ == "__main__":
    unittest.main()
