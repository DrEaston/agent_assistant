import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import database
from core.coordination.pr_provenance import resolve, verify_workflow_run
from core.coordination.pr_review_connector import pr_commit_provider
from core.coordination.pr_reviews import PRReviews


SHA = "a" * 40
PARENT = "b" * 40
BASE = "c" * 40
FP = "d" * 64
ROOT = Path(__file__).resolve().parent.parent
REFRESH_SPEC = importlib.util.spec_from_file_location(
    "studio_267_refresh_prs", ROOT / ".github" / "scripts" / "refresh_prs.py")
refresh_prs = importlib.util.module_from_spec(REFRESH_SPEC)
REFRESH_SPEC.loader.exec_module(refresh_prs)
GATE_SPEC = importlib.util.spec_from_file_location(
    "studio_267_risk_gate", ROOT / ".github" / "scripts" / "risk_gate.py")
risk_gate = importlib.util.module_from_spec(GATE_SPEC)
GATE_SPEC.loader.exec_module(risk_gate)


def commit(sha, login, parents=None):
    return {"sha": sha, "author": {"login": login},
            "parents": [{"sha": item} for item in (parents or [])]}


class Studio267ProvenanceTests(unittest.TestCase):
    def test_studio_267_fingerprinted_check_repairs_incomplete_risk_record(self):
        with tempfile.TemporaryDirectory() as folder:
            db = database.Database(str(Path(folder) / "test.db"))
            try:
                reviews = PRReviews(db)
                reviews.record_risk(612, SHA, "high")
                record, created = reviews.record_risk(
                    612, SHA, "high", ["coordination gate"], FP, [PARENT, BASE])
                self.assertFalse(created)
                self.assertEqual(FP, record["diff_fingerprint"])
                self.assertEqual([PARENT, BASE], record["parents"])
                self.assertEqual(["coordination gate"], record["reasons"])
            finally:
                if db.conn:
                    db.conn.close()

    def test_studio_267_recheck_repairs_head_written_before_historical_builder_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            db = database.Database(str(Path(folder) / "test.db"))
            try:
                reviews = PRReviews(db)
                head = "e" * 40
                reviews.record_risk(629, PARENT, "high", [], FP, [BASE])
                before, _ = reviews.record_risk(629, head, "high", [], FP, [PARENT, BASE])
                self.assertEqual("", before["builder_lane"])
                reviews._conn().execute(
                    "INSERT INTO dieter_pr_builder_heads "
                    "(pr,head_sha,builder_lane,builder_id,report_id,created_at) VALUES (?,?,?,?,?,?)",
                    (629, PARENT, "claude", "historical-github-author", 267, 1))
                db._commit()

                repaired, created = reviews.record_risk(629, head, "high", [], FP, [PARENT, BASE])

                self.assertFalse(created)
                self.assertEqual("claude", repaired["builder_lane"])
                self.assertEqual(267, repaired["report_id"])
            finally:
                if db.conn:
                    db.conn.close()

    def test_studio_267_recheck_carries_builder_through_long_refresh_chain(self):
        with tempfile.TemporaryDirectory() as folder:
            db = database.Database(str(Path(folder) / "test.db"))
            try:
                reviews = PRReviews(db)
                reviews.record_risk(629, PARENT, "high", [], FP, [BASE])
                reviews._conn().execute(
                    "INSERT INTO dieter_pr_builder_heads "
                    "(pr,head_sha,builder_lane,builder_id,report_id,created_at) VALUES (?,?,?,?,?,?)",
                    (629, PARENT, "claude", "historical-github-author", 267, 1))
                db._commit()
                parent = PARENT
                for index in range(8):
                    head = f"{index + 1:040x}"
                    reviews.record_risk(629, head, "high", [], FP, [parent, f"{index + 20:040x}"])
                    parent = head

                repaired, created = reviews.record_risk(629, parent, "high", [], FP,
                                                        [f"{8:040x}", f"{27:040x}"])

                self.assertFalse(created)
                self.assertEqual("claude", repaired["builder_lane"])
                self.assertEqual(267, repaired["report_id"])
            finally:
                if db.conn:
                    db.conn.close()

    def test_studio_267_recheck_sends_exact_head_metadata(self):
        calls = []
        diff = "diff --git a/a b/a\n--- a/a\n+++ b/a\n-old\n+new\n"

        def run(*args, **_kwargs):
            if args[:2] == ("pr", "list"):
                return 0, '[{"number":612,"headRefOid":"' + SHA + '","isDraft":false,"labels":[]}]'
            if args[:2] == ("pr", "diff"):
                return 0, diff
            if args[:2] == ("api", f"repos/{{owner}}/{{repo}}/commits/{SHA}"):
                return 0, '["' + PARENT + '"]'
            return 0, ""

        def ask(*args):
            calls.append(args)
            return {"ok": False}

        risk_gate.recheck(run=run, ask=ask)
        self.assertEqual(risk_gate.diff_fingerprint(diff), calls[0][4])
        self.assertEqual([PARENT], calls[0][5])

    def test_studio_267_automerge_recheck_can_run_without_waiting_for_schedule(self):
        workflow = (ROOT / ".github" / "workflows" / "automerge.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_dispatch:\n", workflow)
        self.assertIn(
            "if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'",
            workflow,
        )
        self.assertIn("python .github/scripts/risk_gate.py recheck", workflow)

    def test_studio_267_recheck_backfills_pre_metadata_provider_anchor(self):
        refresh = "1" * 40
        calls = []
        commits = [commit(PARENT, "claude", ["0" * 40]),
                   commit(refresh, "github-actions[bot]", [PARENT, BASE])]
        commit_calls = []

        def run(*args, **_kwargs):
            if args[:3] == ("api", "--paginate", "--slurp"):
                commit_calls.append(args)
                return 0, json.dumps([commits[:1], commits[1:]])
            if args[:2] == ("api", f"repos/{{owner}}/{{repo}}/compare/{BASE}...{PARENT}"):
                return 0, "diff --git a/a b/a\n--- a/a\n+++ b/a\n-old\n+new\n"
            return 1, ""

        risk_gate.backfill_provider_anchors(612, run, lambda *args: calls.append(args) or {"ok": False})
        self.assertEqual(("api", "--paginate", "--slurp",
                          "repos/{owner}/{repo}/pulls/612/commits?per_page=100"), commit_calls[0])
        self.assertEqual(PARENT, calls[0][1])
        self.assertEqual(risk_gate.diff_fingerprint("diff --git a/a b/a\n--- a/a\n+++ b/a\n-old\n+new\n"),
                         calls[0][4])
        self.assertEqual(["0" * 40], calls[0][5])
        self.assertEqual("claude", calls[0][6])

    def test_studio_267_historical_builder_needs_linked_author_on_pr_commit(self):
        class Response:
            status_code = 200

            def __init__(self, data):
                self.data = data

            def json(self):
                return self.data

        class Client:
            def __init__(self, commits):
                self.commits = commits

            def get(self, *_args, **kwargs):
                return Response(self.commits if kwargs["params"]["page"] == 1 else [])

        old = __import__("os").environ.get("DIETER_GITHUB_TOKEN")
        __import__("os").environ["DIETER_GITHUB_TOKEN"] = "test"
        try:
            self.assertEqual("anthropic", pr_commit_provider(
                612, PARENT, Client([commit(PARENT, "claude")])))
            self.assertEqual("", pr_commit_provider(
                612, PARENT, Client([commit(PARENT, "github-actions[bot]")])))
            self.assertEqual("", pr_commit_provider(
                612, PARENT, Client([commit(BASE, "claude")])))
        finally:
            if old is None:
                __import__("os").environ.pop("DIETER_GITHUB_TOKEN", None)
            else:
                __import__("os").environ["DIETER_GITHUB_TOKEN"] = old

    def test_studio_267_refreshed_head_runs_exact_risk_check_before_ci(self):
        workflow = (ROOT / ".github" / "workflows" / "risk-label.yml").read_text(encoding="utf-8")
        refresh = (ROOT / ".github" / "scripts" / "refresh_prs.py").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn('PR: ${{ inputs.pr || github.event.pull_request.number }}', workflow)
        self.assertIn('HEAD_SHA: ${{ inputs.head_sha || github.event.pull_request.head.sha }}', workflow)
        self.assertIn('risk_gate.py check "$PR" "$HEAD_SHA"', workflow)
        self.assertLess(refresh.index('"risk-label.yml"'), refresh.index('"ci.yml"'))

    def test_studio_267_refresh_waits_past_eventually_consistent_old_head(self):
        class Run:
            def __init__(self):
                self.calls = []
                self.heads = iter(("old-head", "new-head"))

            def __call__(self, *args):
                self.calls.append(args)
                if args[:2] == ("pr", "view"):
                    return 0, next(self.heads)
                return 0, ""

        run = Run()
        pull = {"number": 612, "mergeStateStatus": "BEHIND", "isCrossRepository": False,
                "headRefName": "chat-827-kitchen-taste", "headRefOid": "old-head", "labels": []}
        refresh_prs.refresh([pull], run, can_run_ci=True, pause=lambda _: None)
        risk = next(call for call in run.calls if "risk-label.yml" in call)
        self.assertIn("head_sha=new-head", risk)

    def test_studio_267_workflow_bot_needs_exact_nonconflicting_evidence(self):
        rows = [{"head_sha": SHA, "provider": "anthropic", "evidence_kind": "authenticated_workflow"}]
        result = resolve([commit(SHA, "github-actions[bot]")], rows, SHA, lambda sha: None)
        self.assertTrue(result.ok)
        self.assertEqual({"anthropic"}, result.providers)
        conflict = rows + [{"head_sha": SHA, "provider": "openai", "evidence_kind": "authenticated_workflow"}]
        self.assertEqual("conflicting_provider_evidence",
                         resolve([commit(SHA, "github-actions[bot]")], conflict, SHA, lambda sha: None).refusal)
        self.assertEqual("unknown_workflow_bot",
                         resolve([commit(SHA, "github-actions[bot]")], [], SHA, lambda sha: None).refusal)

    def test_studio_267_workflow_verification_rejects_stale_spoofed_and_wrong_actor(self):
        good = {"id": 4, "workflow_id": 8, "path": ".github/workflows/claude-chat.yml@main",
                "head_sha": SHA, "triggering_actor": {"login": "DrEaston"}, "html_url": "https://example/run/4"}
        evidence, refusal = verify_workflow_run(good, "anthropic", SHA, 12)
        self.assertFalse(refusal)
        self.assertEqual(4, evidence["run_id"])
        for changed, code in [({"head_sha": PARENT}, "workflow_not_exact_head"),
                              ({"path": ".github/workflows/ci.yml"}, "workflow_not_provider_owned"),
                              ({"triggering_actor": {"login": "mallory"}}, "workflow_actor_not_allowed")]:
            run = dict(good, **changed)
            self.assertEqual(code, verify_workflow_run(run, "anthropic", SHA, 12)[1])

    def test_studio_267_refresh_merge_is_neutral_only_when_diff_is_unchanged(self):
        risks = {SHA: {"diff_fingerprint": FP}, PARENT: {"diff_fingerprint": FP}}
        commits = [commit(PARENT, "claude"), commit(SHA, "github-actions[bot]", [PARENT, BASE])]
        result = resolve(commits, [], SHA, risks.get)
        self.assertTrue(result.ok)
        self.assertEqual({"anthropic"}, result.providers)
        risks[SHA] = {"diff_fingerprint": "e" * 64}
        self.assertEqual("unknown_workflow_bot", resolve(commits, [], SHA, risks.get).refusal)

    def test_studio_267_historical_refreshes_carry_only_when_final_diff_matches_provider_head(self):
        old_refresh = "1" * 40
        head = "2" * 40
        rows = [{"head_sha": head, "provider": "anthropic", "evidence_kind": "authenticated_workflow"}]
        commits = [commit(PARENT, "claude"),
                   commit(old_refresh, "github-actions[bot]", [PARENT, BASE]),
                   commit(head, "github-actions[bot]", [old_refresh, BASE])]
        risks = {PARENT: {"diff_fingerprint": FP}, head: {"diff_fingerprint": FP}}
        result = resolve(commits, rows, head, risks.get, lambda sha: sha == BASE)
        self.assertTrue(result.ok)
        self.assertEqual({"anthropic"}, result.providers)
        self.assertIn("historical_unchanged_refresh_merge",
                      [item.get("kind") for item in result.evidence])

        risks[head] = {"diff_fingerprint": "e" * 64}
        self.assertEqual("unknown_workflow_bot",
                         resolve(commits, rows, head, risks.get, lambda sha: sha == BASE).refusal)

    def test_studio_267_historical_refresh_needs_trusted_main_second_parent(self):
        old_refresh = "1" * 40
        head = "2" * 40
        rows = [{"head_sha": head, "provider": "anthropic", "evidence_kind": "authenticated_workflow"}]
        risks = {PARENT: {"diff_fingerprint": FP}, head: {"diff_fingerprint": FP}}
        commits = [commit(PARENT, "claude"),
                   commit(old_refresh, "github-actions[bot]", [PARENT, BASE]),
                   commit(head, "github-actions[bot]", [old_refresh, BASE])]
        self.assertEqual("unknown_workflow_bot",
                         resolve(commits, rows, head, risks.get, lambda _sha: False).refusal)

    def test_studio_267_historical_refresh_needs_an_intact_first_parent_chain(self):
        old_refresh = "1" * 40
        head = "2" * 40
        rows = [{"head_sha": head, "provider": "anthropic", "evidence_kind": "authenticated_workflow"}]
        risks = {PARENT: {"diff_fingerprint": FP}, head: {"diff_fingerprint": FP}}
        commits = [commit(PARENT, "claude"),
                   commit(old_refresh, "github-actions[bot]", [BASE, PARENT]),
                   commit(head, "github-actions[bot]", [old_refresh, BASE])]
        self.assertEqual("unknown_workflow_bot",
                         resolve(commits, rows, head, risks.get, lambda sha: sha == BASE).refusal)

    def test_studio_267_mixed_provider_changes_require_a_third_provider(self):
        commits = [commit(PARENT, "claude"), commit(SHA, "chatgpt-codex-connector[bot]")]
        result = resolve(commits, [], SHA, lambda sha: None)
        self.assertEqual({"anthropic", "openai"}, result.providers)


if __name__ == "__main__":
    unittest.main()
