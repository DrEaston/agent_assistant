import tempfile
import unittest
from pathlib import Path

from core.staged_build_pilot import GATE_FIXTURES, run_gate_fixtures
from core.staged_build_telemetry import InvalidTelemetry, StagedTelemetryStore
from core.usage_monitor.store import UsageStore
from database import Database


class Studio212TrialGateTests(unittest.TestCase):
    def _store(self):
        temporary = tempfile.TemporaryDirectory()
        db = Database(str(Path(temporary.name) / "test.db"))
        store = StagedTelemetryStore(db)
        store.assign(1, 212, task_id="fixture", task_stratum="gate", assignment="staged",
                     runner="codex", profile_name="subscription-pilot", profile_version=1,
                     started_at=1)
        return temporary, db, store

    def test_studio_212_missing_stage_usage_never_reports_a_complete_total(self):
        temporary, db, store = self._store()
        try:
            for sequence, role in enumerate(("plan", "build", "review")):
                store.stage(1, 212, sequence, role=role, tier="strong", actual_model="model-a",
                            started_at=sequence + 1, ended_at=sequence + 2, outcome="complete")
            for session in ("plan", "build"):
                UsageStore(db).upsert_build_usage(1, 212, {
                    "provider": "openai", "runner": "codex_local", "session_id": session,
                    "model": "model-a", "started_at": 1, "ended_at": 2, "duration_seconds": 1,
                    "outcome": "pass", "input_tokens": 10, "cached_input_tokens": 0,
                    "cache_write_tokens": None, "output_tokens": 2, "reasoning_tokens": 0,
                    "source_kind": "app_server", "availability": "current",
                    "unavailable_reason": "",
                }, 3)
            usage = store.export(1)["tasks"][0]["usage"]
            self.assertEqual(usage["completeness"], "partial")
            self.assertIsNone(usage["input_tokens"])
        finally:
            db.conn.close()
            temporary.cleanup()

    def test_studio_212_assignment_cannot_change_after_it_is_recorded(self):
        temporary, db, store = self._store()
        try:
            with self.assertRaisesRegex(InvalidTelemetry, "immutable"):
                store.assign(1, 212, task_id="fixture", task_stratum="gate", assignment="control",
                             runner="codex", profile_name="single-agent", profile_version=1,
                             started_at=1)
        finally:
            db.conn.close()
            temporary.cleanup()

    def test_studio_212_complete_stage_usage_reports_attributable_totals(self):
        temporary, db, store = self._store()
        try:
            for sequence, role in enumerate(("plan", "build", "review")):
                store.stage(1, 212, sequence, role=role, tier="strong", actual_model="model-a",
                            started_at=sequence + 1, ended_at=sequence + 2, outcome="complete")
                UsageStore(db).upsert_build_usage(1, 212, {
                    "provider": "openai", "runner": "codex_local", "session_id": role,
                    "model": "model-a", "started_at": 1, "ended_at": 2, "duration_seconds": 1,
                    "outcome": "pass", "input_tokens": 10, "cached_input_tokens": 1,
                    "cache_write_tokens": None, "output_tokens": 2, "reasoning_tokens": 1,
                    "source_kind": "app_server", "availability": "current",
                    "unavailable_reason": "",
                }, 3)
            usage = store.export(1)["tasks"][0]["usage"]
            self.assertEqual(usage["completeness"], "complete")
            self.assertEqual(usage["input_tokens"], 30)
        finally:
            db.conn.close()
            temporary.cleanup()

    def test_studio_212_three_gate_fixtures_fail_closed_without_calls_or_writes(self):
        results = run_gate_fixtures()
        self.assertEqual([item["task_id"] for item in results],
                         [fixture.task_id for fixture in GATE_FIXTURES])
        self.assertEqual({item["outcome"] for item in results}, {"stopped"})
        self.assertEqual({item["stop_reason"] for item in results},
                         {"out_of_stratum", "invalid_handoff", "approval_required"})
        self.assertEqual(sum(item["provider_calls"] for item in results), 0)
        self.assertEqual(sum(item["writes"] for item in results), 0)


if __name__ == "__main__":
    unittest.main()
