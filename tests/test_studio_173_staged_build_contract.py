import json
import subprocess
import tempfile
import unittest

from pathlib import Path

from core.staged_builds import (
    ContractError, StageContext, StageExecution, StageProfile, preflight_runner, run_staged_build,
    validate_handoff,
)
from core.staged_build_telemetry import InvalidTelemetry, StagedTelemetryStore
from core.staged_build_pilot import FIXTURES, paired_order, run_paired_pilot
from core.usage_monitor.store import UsageStore
from database import Database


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
                handoff = {"goal": "fixture", "acceptance_checks": ["pass"], "expected_files": ["a.py"],
                           "constraints": [], "decisions": [], "unknowns": [], "test_commands": ["test"]}
            elif role in {"build", "repair"}:
                handoff = {"files_changed": ["a.py"], "tests": ["pass"], "deviations": [],
                           "unresolved_risks": [], "commit": "abc"}
            else:
                handoff = reviews.pop(0)
            return StageExecution(handoff, value["reservation_id"], Path(value["worktree"]), read_only,
                                  tests_passed=True if role in {"build", "repair"} else None)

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
        for contradictory in (
            {"verdict": "pass", "repairs": review["repairs"]},
            {"verdict": "repair", "repairs": []},
            {"verdict": "repair", "repairs": [{"severity": "low", "evidence": " ", "instruction": "fix"}]},
        ):
            with self.assertRaises(ContractError):
                validate_handoff("review", contradictory)

    def test_studio_173_executor_fails_closed_on_isolation_or_test_failure(self):
        context = StageContext("lease", Path("worktree"), "codex")

        def unsafe_execute(role, tier, read_only, value):
            handoff = {"goal": "fixture", "acceptance_checks": [], "expected_files": [], "constraints": [],
                       "decisions": [], "unknowns": [], "test_commands": []}
            return StageExecution(handoff, "other-lease", context.worktree, read_only)

        with self.assertRaisesRegex(ContractError, "active reservation"):
            run_staged_build(context, self._profile(), {}, unsafe_execute, enabled=True)

        calls, execute = self._handoffs([{"verdict": "pass", "repairs": []}])

        def failed_tests(role, tier, read_only, value):
            result = execute(role, tier, read_only, value)
            if role == "build":
                return StageExecution(result.handoff, result.reservation_id, result.worktree,
                                      result.read_only, tests_passed=False)
            return result

        with self.assertRaisesRegex(ContractError, "tests did not pass"):
            run_staged_build(context, self._profile(), {}, failed_tests, enabled=True)
        self.assertEqual([call[0] for call in calls], ["plan", "build"])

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

    def test_studio_173_telemetry_is_idempotent_and_joins_supported_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "test.db"))
            store = StagedTelemetryStore(db)
            args = dict(task_id="fixture-1", task_stratum="localized-bug", assignment="staged",
                        runner="codex", profile_name="subscription-pilot", profile_version=1,
                        cli_version="codex-1.2", started_at=10)
            store.assign(1, 173, **args)
            store.assign(1, 173, **args)
            store.stage(1, 173, 0, role="plan", tier="strong", actual_model="model-a",
                        started_at=10, ended_at=12, outcome="complete")
            store.stage(1, 173, 0, role="plan", tier="strong", actual_model="model-a",
                        started_at=10, ended_at=13, outcome="complete")
            UsageStore(db).upsert_build_usage(1, 173, {
                "provider": "openai", "runner": "codex_local", "session_id": "session-1",
                "model": "model-a", "started_at": 10, "ended_at": 13, "duration_seconds": 3,
                "outcome": "pass", "input_tokens": 20, "cached_input_tokens": None,
                "cache_write_tokens": None, "output_tokens": 5, "reasoning_tokens": None,
                "source_kind": "app_server", "availability": "current", "unavailable_reason": "",
            }, 14)
            store.outcome(1, 173, ended_at=15, first_pass_success=True, repair_attempts=0,
                          extra_test_runs=0, files_changed_after_review=0, lines_changed_after_review=0,
                          regression_count=0, ci_outcome="pass", merge_outcome="not_run",
                          deploy_outcome="not_run")
            exported = store.export(1)
            self.assertEqual(len(exported["tasks"]), 1)
            self.assertEqual(exported["tasks"][0]["stage_seconds"], 3)
            self.assertEqual(exported["tasks"][0]["usage"]["input_tokens"], 20)
            db.conn.close()
            db.conn = None

    def test_studio_173_telemetry_keeps_unknown_usage_and_rejects_private_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "test.db"))
            store = StagedTelemetryStore(db)
            store.assign(1, 1, task_id="fixture", task_stratum="docs", assignment="control",
                         runner="claude", profile_name="single-agent", profile_version=1, started_at=1)
            exported = store.export(1)["tasks"][0]
            self.assertIsNone(exported["usage"]["input_tokens"])
            self.assertNotIn("prompt", exported)
            with self.assertRaises((TypeError, InvalidTelemetry)):
                store.assign(1, 2, task_id="fixture", task_stratum="docs", assignment="control",
                             runner="claude", profile_name="single-agent", profile_version=1,
                             started_at=1, prompt="private")
            with self.assertRaises(InvalidTelemetry):
                store.stage(1, 1, 0, role="plan", tier="strong", actual_model="private\ntext",
                            started_at=1, ended_at=2, outcome="complete")
            db.conn.close()
            db.conn = None

    def test_studio_173_pilot_pairs_every_fixture_without_provider_calls(self):
        result = run_paired_pilot()
        self.assertEqual(len(result["runs"]), len(FIXTURES) * 2)
        self.assertEqual(
            {(run["task_id"], run["assignment"]) for run in result["runs"]},
            {(fixture.task_id, arm) for fixture in FIXTURES for arm in ("control", "staged")},
        )
        self.assertEqual(result["aggregates"]["control"]["passes"], len(FIXTURES))
        self.assertEqual(result["aggregates"]["staged"]["passes"], len(FIXTURES))
        self.assertEqual(sum(run["provider_calls"] for run in result["runs"]), 0)

    def test_studio_173_pilot_order_and_single_repair_are_bounded(self):
        self.assertEqual(paired_order(), paired_order())
        self.assertNotEqual(paired_order(), paired_order(174))
        staged = [run for run in run_paired_pilot()["runs"] if run["assignment"] == "staged"]
        self.assertLessEqual(max(run["repair_attempts"] for run in staged), 1)
        self.assertEqual(sum(run["repair_attempts"] for run in staged), 2)


if __name__ == "__main__":
    unittest.main()
