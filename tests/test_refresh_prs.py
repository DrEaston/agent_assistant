"""Tests for the lean refresh_prs, merge_risk, and risk_gate scripts."""

import importlib.util
import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


refresh_prs = _load("refresh_prs")
merge_risk = _load("merge_risk")
risk_gate = _load("risk_gate")


class LeanRefreshPrsTests(unittest.TestCase):
    def test_clean_behind_pr_is_not_rewritten_with_bot_merge_commits(self):
        calls = []
        done = refresh_prs.refresh(
            [{"number": 612, "mergeStateStatus": "BEHIND", "behindBy": 10, "labels": []}],
            run=lambda *a: (calls.append(a), (0, ""))[1],
        )
        self.assertEqual(done, {})
        self.assertEqual(calls, [])

    def test_dirty_pr_is_flagged_with_needs_refresh(self):
        calls = []
        done = refresh_prs.refresh(
            [{"number": 613, "mergeStateStatus": "DIRTY", "labels": []}],
            run=lambda *a: (calls.append(a), (0, ""))[1],
        )
        self.assertEqual(done, {"613": "flag-conflict"})
        self.assertEqual(calls[0], ("pr", "edit", "613", "--add-label", "needs-refresh"))
        self.assertEqual(calls[1][0:3], ("pr", "comment", "613"))

    def test_clean_pr_clears_stale_needs_refresh_label(self):
        calls = []
        done = refresh_prs.refresh(
            [{"number": 614, "mergeStateStatus": "CLEAN", "labels": [{"name": "needs-refresh"}]}],
            run=lambda *a: (calls.append(a), (0, ""))[1],
        )
        self.assertEqual(done, {"614": "clear"})
        self.assertEqual(calls, [("pr", "edit", "614", "--remove-label", "needs-refresh")])

    def test_fork_pr_is_never_touched(self):
        calls = []
        done = refresh_prs.refresh(
            [{"number": 615, "isCrossRepository": True, "mergeStateStatus": "DIRTY", "labels": []}],
            run=lambda *a: (calls.append(a), (0, ""))[1],
        )
        self.assertEqual(done, {})
        self.assertEqual(calls, [])


class LeanMergeRiskAndGateTests(unittest.TestCase):
    def test_agent_guide_high_risk_list_matches_the_gate(self):
        guide = (SCRIPTS.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        documented = (
            "high includes control-plane scripts and workflows, connector authorization boundaries, build workers,\n"
            "   security and merge-gate tests, removed test files or net-removed test functions, `cloud_persistence.py`,\n"
            "   `core/security/`, `approval_flow.py`, `core/connector/oauth.py`, or a path about billing, payment, checkout,\n   "
            "Instacart or orders."
        )
        self.assertIn(documented, guide)
        self.assertEqual(
            tuple(pattern.pattern for pattern, _ in merge_risk.HIGH_PATHS),
            (
                r"^\.github/scripts/",
                r"^\.github/workflows/[^/]+\.ya?ml$",
                r"^cloud_persistence\.py$",
                r"^core/security/",
                r"^approval_flow\.py$",
                r"^core/connector/oauth\.py$",
                r"^core/connector/(authorization|server)\.py$",
                r"^scripts/[^/]*_build_worker\.py$",
                r"^tests/test_(merge_gate|studio_246_defensive_security|studio_234_security_evaluation_plan)\.py$",
                r"billing|payment|checkout|instacart|(^|[/_.-])orders?([/_.-]|$)",
            ),
        )

    def test_docs_and_tests_are_low_ordinary_app_and_store_are_normal(self):
        self.assertEqual(merge_risk.classify(["docs/plan.md", "tests/test_x.py"])[0], "low")
        self.assertEqual(merge_risk.classify(["apps/kitchen/store.py", "api.py"])[0], "normal")

    def test_safety_workflows_oauth_persistence_and_billing_are_high(self):
        for path in (
            ".github/workflows/deploy.yml",
            ".github/workflows/automerge.yml",
            "cloud_persistence.py",
            "core/connector/oauth.py",
            "core/security/rules.py",
            "approval_flow.py",
            "apps/kitchen/instacart.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(merge_risk.classify([path])[0], "high")

    def test_risk_gate_allows_normal_and_holds_high_for_curtis(self):
        calls = []

        def fake_gh(*args, stdin=None):
            calls.append(args)
            if args[:2] == ("pr", "diff"):
                return 0, "diff --git a/apps/kitchen/store.py b/apps/kitchen/store.py\n+CREATE TABLE t(id int)\n"
            if args[:2] == ("pr", "view"):
                return 0, json.dumps([])
            return 0, ""

        ok, reason = risk_gate.check(700, "abcdef1234567", run=fake_gh)
        self.assertTrue(ok)
        self.assertIn("normal risk", reason)

        calls.clear()

        def fake_high_gh(*args, stdin=None):
            calls.append(args)
            if args[:2] == ("pr", "diff"):
                return 0, "diff --git a/core/connector/oauth.py b/core/connector/oauth.py\n+x = 1\n"
            if args[:2] == ("pr", "view"):
                return 0, json.dumps([])
            return 0, ""

        ok, reason = risk_gate.check(701, "abcdef1234567", run=fake_high_gh)
        self.assertFalse(ok)
        self.assertIn("held for Curtis", reason)
        self.assertIn(("pr", "edit", "701", "--add-label", "hold"), calls)


if __name__ == "__main__":
    unittest.main()
