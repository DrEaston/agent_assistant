import json
import subprocess
import unittest

from pathlib import Path

from core.staged_builds import (
    ContractError, StageContext, StageProfile, preflight_runner, run_staged_build, validate_handoff,
)


class Studio173StageContractTests(unittest.TestCase):
    def _profile(self):
        return StageProfile.from_dict({
            "name": "subscription-pilot", "version": 1,
            "stages": {"plan": "strong", "build": "economical", "review": "strong", "repair": "economical"},
        })

    def _handoffs(self, reviews):
        calls = []

        def execute(role, tier, read_only, value):
            calls.append((role, tier, read_only, value))
            if role == "plan":
                return {"goal": "fixture", "acceptance_checks": ["pass"], "expected_files": ["a.py"],
                        "constraints": [], "decisions": [], "unknowns": [], "test_commands": ["test"]}
            if role in {"build", "repair"}:
                return {"files_changed": ["a.py"], "tests": ["pass"], "deviations": [],
                        "unresolved_risks": [], "commit": "abc"}
            return reviews.pop(0)

        return calls, execute

    def test_studio_173_orchestration_keeps_one_reservation_worktree_and_builder_only_writes(self):
        calls, execute = self._handoffs([{"verdict": "pass", "repairs": []}])
        context = StageContext("lease-1", Path("fixture-worktree"), "codex")
        result = run_staged_build(context, self._profile(), {"id": 173}, execute, enabled=True)
        self.assertEqual(result.outcome, "pass")
        self.assertEqual([(role, read_only) for role, _, read_only, _ in calls],
                         [("plan", True), ("build", False), ("review", True)])
        self.assertEqual({call[3]["reservation_id"] for call in calls}, {"lease-1"})
        self.assertEqual({call[3]["worktree"] for call in calls}, {str(context.worktree)})

    def test_studio_173_one_repair_and_final_review_bound_the_escalation(self):
        repairs = [{"severity": "high", "evidence": "unsafe", "instruction": "fix"}]
        calls, execute = self._handoffs([
            {"verdict": "repair", "repairs": repairs},
            {"verdict": "repair", "repairs": repairs},
        ])
        result = run_staged_build(StageContext("lease", Path("worktree"), "claude"),
                                  self._profile(), {}, execute, enabled=True)
        self.assertEqual(result.outcome, "repair")
        self.assertEqual([call[0] for call in calls], ["plan", "build", "review", "repair", "review"])
        self.assertEqual(calls[3][1], "strong")
        self.assertEqual(result.events[3].escalation_reason, "high_severity")

    def test_studio_173_kill_switch_and_mode_fail_closed(self):
        calls, execute = self._handoffs([])
        with self.assertRaises(ContractError):
            run_staged_build(StageContext("lease", Path("worktree"), "codex"),
                             self._profile(), {}, execute, enabled=False)
        with self.assertRaises(ContractError):
            StageContext("lease", Path("worktree"), "codex", mode="live")
        self.assertEqual(calls, [])

    def test_studio_173_profile_keeps_runner_and_provider_names_out(self):
        profile = StageProfile.from_dict({
            "name": "subscription-pilot", "version": 1,
            "stages": {"plan": "strong", "build": "economical", "review": "strong", "repair": "economical"},
        })
        self.assertEqual(profile.stages["build"], "economical")
        with self.assertRaises(ContractError):
            StageProfile.from_dict({"name": "bad", "version": 1, "stages": {"plan": "claude-opus"}})

    def test_studio_173_handoffs_are_exact_bounded_and_json_safe(self):
        plan = {
            "goal": "change a fixture", "acceptance_checks": ["tests pass"], "expected_files": ["example.py"],
            "constraints": [], "decisions": [], "unknowns": [], "test_commands": ["python -m unittest"],
        }
        self.assertEqual(validate_handoff("plan", plan), plan)
        for bad in ({**plan, "transcript": "private"}, {**plan, "goal": "x" * 4001},
                    {**plan, "expected_files": ["x"] * 51}):
            with self.assertRaises(ContractError):
                validate_handoff("plan", bad)

    def test_studio_173_review_repairs_have_bounded_structured_evidence(self):
        review = {"verdict": "repair", "repairs": [
            {"severity": "high", "evidence": "a test fails", "instruction": "fix the parser"}
        ]}
        self.assertEqual(validate_handoff("review", review), review)
        with self.assertRaises(ContractError):
            validate_handoff("review", {"verdict": "repair", "repairs": [{"severity": "urgent"}]})

    def test_studio_173_preflight_is_read_only_and_unknown_stays_unknown(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            output = "codex 1.2" if "--version" in command else "--model --json --output-last-message"
            return subprocess.CompletedProcess(command, 0, output, "")

        capability = preflight_runner("codex", which=lambda _: "codex", run=run)
        self.assertEqual(calls, [["codex", "--version"], ["codex", "exec", "--help"]])
        self.assertTrue(capability.model_flag)
        self.assertTrue(capability.structured_output)
        self.assertEqual(capability.model_availability, "unknown")
        self.assertEqual(capability.usage_counters, "unknown")

    def test_studio_173_missing_or_failed_runner_fails_closed(self):
        missing = preflight_runner("claude", which=lambda _: None)
        self.assertFalse(missing.installed)
        self.assertEqual(missing.model_availability, "unknown")

        def fail(*args, **kwargs):
            raise subprocess.TimeoutExpired("claude", 10)

        failed = preflight_runner("claude", which=lambda _: "claude", run=fail)
        self.assertTrue(failed.installed)
        self.assertFalse(failed.model_flag)
        self.assertEqual(failed.error, "TimeoutExpired")


if __name__ == "__main__":
    unittest.main()
