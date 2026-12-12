import json
import subprocess
import unittest

from core.staged_builds import ContractError, StageProfile, preflight_runner, validate_handoff


class Studio173StageContractTests(unittest.TestCase):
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
