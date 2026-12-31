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


def _ready(number, **overrides):
    pull = {
        "number": number, "baseRefName": "main", "mergeStateStatus": "BEHIND", "behindBy": 2, "labels": [],
        "isDraft": False,
        "headRefOid": "aaaaaaa1111", "headRefName": f"codex/branch-{number}", "body": "",
        "statusCheckRollup": [{"workflowName": "ci", "name": "tests", "status": "COMPLETED",
                               "conclusion": "SUCCESS"}],
    }
    pull.update(overrides)
    return pull


class _FakeGh:
    """Stands in for gh: update-branch, the PR's head before and after, and its own file changes."""

    def __init__(self, new_head, update_code=0, files_before=None, files_after=None):
        self.calls = []
        self.new_head = new_head
        self.update_code = update_code
        self.updated = False
        self.files_before = files_before or {}
        self.files_after = files_after or {}

    def __call__(self, *args):
        self.calls.append(args)
        if args[:3] == ("api", "-X", "PUT"):
            self.updated = self.update_code == 0
            return self.update_code, ""
        if args[:2] == ("pr", "view"):
            return 0, self.new_head if self.updated else "aaaaaaa1111"
        if args[0] == "api" and args[1].endswith("/files"):
            files = self.files_after if self.updated else self.files_before
            lines = [json.dumps({"filename": k, "status": v[0], "patch": v[1], "sha": v[2] if len(v) > 2 else "s"})
                     for k, v in files.items()]
            return 0, "\n".join(lines)
        return 0, ""


class LeanRefreshPrsTests(unittest.TestCase):
    def test_behind_pr_that_is_not_ready_is_left_alone(self):
        # Pending or missing ci, drafts, hold and risk-high: no bot merge commits on work in progress (#653).
        cases = [
            _ready(612, statusCheckRollup=[]),
            _ready(612, statusCheckRollup=[{"workflowName": "ci", "status": "IN_PROGRESS", "conclusion": ""}]),
            _ready(612, statusCheckRollup=[{"workflowName": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]),
            _ready(612, isDraft=True),
            _ready(612, labels=[{"name": "hold"}]),
            _ready(612, labels=[{"name": "risk-high"}]),
            _ready(612, risk="high"),
            _ready(612, baseRefName="feature-branch"),
        ]
        for pull in cases:
            with self.subTest(pull=pull):
                calls = []
                done = refresh_prs.refresh([pull], run=lambda *a: (calls.append(a), (0, ""))[1])
                self.assertEqual(done, {})
                self.assertEqual(calls, [])

    def test_ready_green_behind_pr_is_updated_with_expected_head(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        done = refresh_prs.refresh([_ready(620)], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"620": "updated"})
        self.assertIn(("api", "-X", "PUT", "repos/{owner}/{repo}/pulls/620/update-branch",
                       "-f", "expected_head_sha=aaaaaaa1111"), fake.calls)
        self.assertFalse(any(call[:2] == ("workflow", "run") for call in fake.calls))
        self.assertFalse(any(call[:2] == ("pr", "comment") for call in fake.calls))

    def test_behind_by_counts_when_github_says_clean(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        done = refresh_prs.refresh([_ready(621, mergeStateStatus="CLEAN", behindBy=3)], run=fake, can_run_ci=True,
                                   pause=lambda _s: None)
        self.assertEqual(done, {"621": "updated"})

    def test_without_refresh_token_ci_is_started_on_the_new_head(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        refresh_prs.refresh([_ready(622)], run=fake, can_run_ci=False, pause=lambda _s: None)
        self.assertIn(("workflow", "run", "ci.yml", "--ref", "codex/branch-622"), fake.calls)

    def test_update_refused_by_github_is_reported_and_nothing_else_happens(self):
        fake = _FakeGh(new_head="bbbbbbb2222", update_code=1)
        done = refresh_prs.refresh([_ready(623)], run=fake, can_run_ci=False, pause=lambda _s: None)
        self.assertEqual(done, {"623": "update-failed"})
        self.assertFalse(any(call[:2] in (("workflow", "run"), ("pr", "comment")) for call in fake.calls))

    def test_reviewed_pr_with_same_own_changes_keeps_its_review(self):
        files = {"apps/x.py": ("modified", "@@ -1 +1 @@\n-a\n+b")}
        fake = _FakeGh(new_head="bbbbbbb2222", files_before=files, files_after=files)
        pull = _ready(624, body="Needs independent review before merge.")
        done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"624": "updated"})
        comments = [call for call in fake.calls if call[:2] == ("pr", "comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("still applies", comments[0][-1])
        self.assertNotIn(("pr", "ready", "624", "--undo"), fake.calls)

    def test_reviewed_pr_whose_own_changes_differ_goes_back_to_draft(self):
        fake = _FakeGh(new_head="bbbbbbb2222",
                       files_before={"apps/x.py": ("modified", "@@ -1 +1 @@\n-a\n+b")},
                       files_after={"apps/x.py": ("modified", "@@ -1 +1 @@\n-a\n+c")})
        pull = _ready(625, body="Needs independent review before merge.")
        done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"625": "updated-needs-review"})
        self.assertIn(("pr", "ready", "625", "--undo"), fake.calls)
        self.assertIn("review", [c for c in fake.calls if c[:2] == ("pr", "comment")][0][-1])

    def test_reviewed_pr_whose_binary_file_changed_goes_back_to_draft(self):
        # GitHub sends no patch for a binary file, so its blob sha decides.
        fake = _FakeGh(new_head="bbbbbbb2222",
                       files_before={"media/logo.png": ("modified", None, "1111")},
                       files_after={"media/logo.png": ("modified", None, "2222")})
        pull = _ready(627, body="Needs independent review before merge.")
        done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"627": "updated-needs-review"})
        self.assertIn(("pr", "ready", "627", "--undo"), fake.calls)

    def test_flagged_pr_that_resolved_its_conflict_is_cleared_then_updated(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        done = refresh_prs.refresh([_ready(626, labels=[{"name": "needs-refresh"}])], run=fake, can_run_ci=True,
                                   pause=lambda _s: None)
        self.assertEqual(done, {"626": "updated"})
        self.assertIn(("pr", "edit", "626", "--remove-label", "needs-refresh"), fake.calls)

    def test_workflow_runs_after_ci_and_updates_with_refresh_token(self):
        text = (SCRIPTS.parent / "workflows" / "refresh-prs.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_run:", text)
        self.assertIn("workflows: [ci]", text)
        self.assertIn("secrets.REFRESH_TOKEN || secrets.GITHUB_TOKEN", text)
        self.assertIn("REFRESH_CAN_RUN_CI: ${{ secrets.REFRESH_TOKEN != '' }}", text)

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
