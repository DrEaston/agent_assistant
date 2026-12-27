"""Regression tests for pull-request merge-risk classification."""

import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).parents[1] / ".github" / "scripts" / "merge_risk.py"
SPEC = importlib.util.spec_from_file_location("merge_risk_under_test", SCRIPT)
merge_risk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(merge_risk)


def diff(path, body="+ordinary addition"):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{body}\n"


class MergeRiskTests(unittest.TestCase):
    def classify_diff(self, text):
        paths, added = merge_risk.parse_diff(text)
        return merge_risk.classify(paths, added)

    def test_control_plane_paths_are_high_risk(self):
        paths = (
            ".github/scripts/merge_risk.py",
            ".github/scripts/other.py",
            ".github/workflows/ci.yml",
            ".github/workflows/risk-label.yaml",
            "core/connector/authorization.py",
            "core/connector/server.py",
            "scripts/codex_build_worker.py",
            "scripts/claude_build_worker.py",
            "tests/test_merge_gate.py",
            "tests/test_studio_246_defensive_security.py",
            "tests/test_studio_234_security_evaluation_plan.py",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual("high", merge_risk.classify([path])[0])

    def test_deleted_test_file_is_high_risk(self):
        text = (
            "diff --git a/tests/test_widget.py b/tests/test_widget.py\n"
            "deleted file mode 100644\n--- a/tests/test_widget.py\n+++ /dev/null\n"
            "-def test_widget():\n-    pass\n"
        )
        risk, reasons = self.classify_diff(text)
        self.assertEqual("high", risk)
        self.assertTrue(any("deleted test file" in reason for reason in reasons))

    def test_net_removed_test_function_is_high_risk(self):
        risk, reasons = self.classify_diff(diff(
            "tests/test_widget.py", "-def test_one():\n-    pass\n+def helper():\n+    pass"
        ))
        self.assertEqual("high", risk)
        self.assertTrue(any("net removed test functions" in reason for reason in reasons))

    def test_renamed_or_replaced_test_is_not_a_net_removal(self):
        risk, _ = self.classify_diff(diff(
            "tests/test_widget.py", "-def test_old():\n+def test_new():"
        ))
        self.assertEqual("low", risk)

    def test_additive_test_and_docs_changes_stay_low_risk(self):
        text = diff("tests/test_widget.py", "+def test_new():\n+    pass") + diff("docs/guide.md")
        self.assertEqual("low", self.classify_diff(text)[0])

    def test_ordinary_app_change_stays_normal_risk(self):
        self.assertEqual("normal", self.classify_diff(diff("apps/kitchen/routes.py"))[0])

    def test_empty_or_unreadable_diff_is_high_risk(self):
        for text in ("", "not a unified diff"):
            with self.subTest(text=text):
                self.assertEqual("high", self.classify_diff(text)[0])


if __name__ == "__main__":
    unittest.main()
