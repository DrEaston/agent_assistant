"""Tests for the lean refresh_prs, merge_risk, and risk_gate scripts."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
    """Stands in for gh: update-branch and the PR's head before and after."""

    def __init__(self, new_head, update_code=0):
        self.calls = []
        self.new_head = new_head
        self.update_code = update_code
        self.updated = False

    def __call__(self, *args):
        self.calls.append(args)
        if args[:3] == ("api", "-X", "PUT"):
            self.updated = self.update_code == 0
            return self.update_code, ""
        if args[:2] == ("pr", "view"):
            return 0, self.new_head if self.updated else "aaaaaaa1111"
        return 0, ""


class MainOnlyTests(unittest.TestCase):
    """Exercise the same shallow main checkout and Git objects as the refresh workflow."""

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.root).decode().strip()

    def commit(self, filename, data):
        (self.root / filename).write_bytes(data)
        self.git("add", filename)
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / "checkout"
        self.git("init", "-q", "-b", "main")
        self.commit("base", b"common\n")
        self.git("switch", "-qc", "topic")
        self.commit("text", b"reviewed\n")
        self.old = self.commit("image", b"\x00original")
        self.git("switch", "-q", "main")
        self.commit("unrelated", b"main\n")
        self.git("clone", "-q", "--no-local", "--depth=1", ".", str(self.checkout))
        self.git("switch", "-q", "topic")
        self.git("merge", "-q", "--no-edit", "main")
        self.new = self.git("rev-parse", "HEAD")

    def test_genuine_merge_of_main_preserves_text_and_binary_diff(self):
        self.assertTrue(refresh_prs.main_only(self.old, self.new, self.checkout))

    def test_extra_push_even_with_identical_contents_is_not_the_update(self):
        self.git("commit", "--allow-empty", "-qm", "extra push")
        self.assertFalse(refresh_prs.main_only(self.old, self.git("rev-parse", "HEAD"), self.checkout))

    def test_second_parent_must_be_from_main(self):
        self.git("switch", "-qc", "other", "main")
        other = self.commit("other", b"not main\n")
        # Same tree as the real merge, but a different second parent.
        wrong = self.git("commit-tree", self.new + "^{tree}", "-p", self.old, "-p", other, "-m", "wrong")
        self.assertFalse(refresh_prs.main_only(self.old, wrong, self.checkout))

    def test_changed_binary_or_text_in_merge_invalidates_review(self):
        for filename, data in (("image", b"\x00changed"), ("text", b"changed\n")):
            with self.subTest(filename=filename):
                (self.root / filename).write_bytes(data)
                self.git("add", filename)
                head = self.git("commit-tree", self.git("write-tree"), "-p", self.old, "-p", "main", "-m", "edit")
                self.assertFalse(refresh_prs.main_only(self.old, head, self.checkout))
                self.git("restore", "--source=HEAD", "--staged", "--worktree", filename)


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
        fake = _FakeGh(new_head="bbbbbbb2222")
        pull = _ready(624, body="Needs independent review before merge.")
        with patch.object(refresh_prs, "main_only", return_value=True) as check:
            done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        check.assert_called_once_with(pull["headRefOid"], fake.new_head)
        self.assertEqual(done, {"624": "updated"})
        comments = [call for call in fake.calls if call[:2] == ("pr", "comment")]
        self.assertEqual(len(comments), 1)
        self.assertIn("still applies", comments[0][-1])
        self.assertEqual(fake.calls[0], ("pr", "ready", "624", "--undo"))
        self.assertEqual(fake.calls[-1], ("pr", "ready", "624"))

    def test_reviewed_pr_whose_own_changes_differ_goes_back_to_draft(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        pull = _ready(625, body="Needs independent review before merge.")
        with patch.object(refresh_prs, "main_only", return_value=False):
            done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"625": "updated-needs-review"})
        self.assertIn(("pr", "ready", "625", "--undo"), fake.calls)
        self.assertNotIn(("pr", "ready", "625"), fake.calls)
        self.assertIn("Review the latest commit", fake.calls[-1][-1])

    def test_push_during_comparison_stays_in_draft(self):
        fake = _FakeGh(new_head="bbbbbbb2222")
        pull = _ready(627, body="Needs independent review before merge.")
        def compare(*args):
            fake.new_head = "ccccccc3333"
            return True
        with patch.object(refresh_prs, "main_only", side_effect=compare):
            done = refresh_prs.refresh([pull], run=fake, can_run_ci=True, pause=lambda _s: None)
        self.assertEqual(done, {"627": "updated-needs-review"})
        self.assertNotIn(("pr", "ready", "627"), fake.calls)
        self.assertNotIn("still applies", fake.calls[-1][-1])

    def test_failed_draft_prevents_update(self):
        calls = []
        result = refresh_prs.update(_ready(628, body="Independent review"),
                                    run=lambda *args: (calls.append(args) or 1, ""))
        self.assertEqual(result, "draft-failed")
        self.assertEqual(calls, [("pr", "ready", "628", "--undo")])

    def test_unavailable_comparison_never_reuses_review(self):
        with patch.object(subprocess, "check_output", side_effect=OSError("unavailable")):
            self.assertFalse(refresh_prs.main_only("a" * 40, "b" * 40))

    def test_review_note_is_required_before_leaving_draft(self):
        fake = _FakeGh(new_head="bbbbbbb2222")

        def run(*args):
            if args[:2] == ("pr", "comment"):
                return 1, ""
            return fake(*args)

        with patch.object(refresh_prs, "main_only", return_value=True):
            result = refresh_prs.update(_ready(629, body="Independent review"), run)
        self.assertEqual(result, "review-note-failed")
        self.assertNotIn(("pr", "ready", "629"), fake.calls)
        self.assertFalse(any(c[:2] == ("workflow", "run") for c in fake.calls))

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
