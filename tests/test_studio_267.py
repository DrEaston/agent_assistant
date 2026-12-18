import unittest
from pathlib import Path

from core.coordination.pr_provenance import resolve, verify_workflow_run


SHA = "a" * 40
PARENT = "b" * 40
BASE = "c" * 40
FP = "d" * 64
ROOT = Path(__file__).resolve().parent.parent


def commit(sha, login, parents=None):
    return {"sha": sha, "author": {"login": login},
            "parents": [{"sha": item} for item in (parents or [])]}


class Studio267ProvenanceTests(unittest.TestCase):
    def test_studio_267_refreshed_head_runs_exact_risk_check_before_ci(self):
        workflow = (ROOT / ".github" / "workflows" / "risk-label.yml").read_text(encoding="utf-8")
        refresh = (ROOT / ".github" / "scripts" / "refresh_prs.py").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn('PR: ${{ inputs.pr || github.event.pull_request.number }}', workflow)
        self.assertIn('HEAD_SHA: ${{ inputs.head_sha || github.event.pull_request.head.sha }}', workflow)
        self.assertIn('risk_gate.py check "$PR" "$HEAD_SHA"', workflow)
        self.assertLess(refresh.index('"risk-label.yml"'), refresh.index('"ci.yml"'))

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

    def test_studio_267_mixed_provider_changes_require_a_third_provider(self):
        commits = [commit(PARENT, "claude"), commit(SHA, "chatgpt-codex-connector[bot]")]
        result = resolve(commits, [], SHA, lambda sha: None)
        self.assertEqual({"anthropic", "openai"}, result.providers)


if __name__ == "__main__":
    unittest.main()
