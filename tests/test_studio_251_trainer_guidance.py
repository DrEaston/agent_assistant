import unittest
import tempfile
from datetime import date
from pathlib import Path
from unittest import mock

from apps.trainer.guidance import recommend
from apps.trainer import guidance_store
from database import Database


def base(**changes):
    data = {"mode": "self_coached", "goal": "Develop aerobic consistency", "block_purpose": "base",
            "session_intent": "easy aerobic", "planned_load": 100, "completed_load": 100,
            "prior_week_load": 100, "consistent_weeks": 3, "recovery": "good", "symptoms": [],
            "interrupted_days": 0, "evidence": [{"source": "coros", "measure": "duration", "validated": True}],
            "missing": []}
    data.update(changes)
    return data


class Studio251TrainerGuidanceTest(unittest.TestCase):
    def test_progress_is_small_explicit_and_never_automatic(self):
        result = recommend(base())
        self.assertEqual("progress", result["decision"])
        self.assertIn("no more than 5%", result["alternatives"][0])
        self.assertTrue(result["requires_acceptance"])
        self.assertFalse(result["automatic_plan_change"])

    def test_injury_symptoms_override_progress_without_diagnosis(self):
        result = recommend(base(symptoms=["new calf pain"]))
        self.assertEqual("review", result["decision"])
        self.assertFalse(result["clinical"])
        self.assertIn("qualified", " ".join(result["reasons"] + result["alternatives"]))

    def test_recovery_interruption_and_unusual_load_are_conservative(self):
        self.assertEqual("modify", recommend(base(recovery="poor"))["decision"])
        self.assertEqual("modify", recommend(base(interrupted_days=7))["decision"])
        self.assertEqual("modify", recommend(base(planned_load=111))["decision"])

    def test_missing_data_maintains_with_low_confidence(self):
        result = recommend(base(recovery="unknown", evidence=[], missing=["recovery_feedback"]))
        self.assertEqual(("maintain", "low"), (result["decision"], result["confidence"]))
        self.assertEqual(["permitted_evidence", "recovery_feedback"], result["missing"])

    def test_coach_conflict_requires_review_and_never_overrides(self):
        result = recommend(base(mode="coached", coach_change_pending=True))
        self.assertEqual("review", result["decision"])
        self.assertIn("coach", result["reasons"][0])
        self.assertFalse(result["automatic_plan_change"])

    def test_restricted_source_is_separated_from_ai_evidence(self):
        result = recommend(base(evidence=[{"source": "strava", "measure": "relative_effort"},
                                          {"source": "fit", "measure": "duration"}]))
        self.assertEqual(["fit"], [x["source"] for x in result["evidence"]])
        self.assertEqual(["strava"], [x["source"] for x in result["restricted_evidence"]])

    def test_restricted_evidence_alone_never_supports_progress(self):
        result = recommend(base(evidence=[{"source": "strava", "measure": "relative_effort"}]))
        self.assertEqual(("maintain", "low"), (result["decision"], result["confidence"]))
        self.assertIn("permitted_evidence", result["missing"])
        self.assertEqual([], result["evidence"])

    def test_decision_id_is_stable_and_changes_with_the_decision(self):
        self.assertEqual(recommend(base())["decision_id"], recommend(base())["decision_id"])
        self.assertNotEqual(recommend(base())["decision_id"], recommend(base(recovery="poor"))["decision_id"])

    def test_rejects_unknown_mode(self):
        with self.assertRaises(ValueError):
            recommend(base(mode="automatic"))


class FakePlan:
    def __init__(self, current_miles=38):
        self.current_miles = current_miles
        self.calls = []

    def week_view(self, day, today=None):
        self.calls.append(day)
        current = len(self.calls) == 1
        run = {"source": "coros", "title": "Easy run"}
        return {
            "week": {"goals": ["Build consistently"], "review": "Base"},
            "days": [{"date": "2026-12-15", "is_today": True,
                      "sessions": [{"title": "Easy run"}], "strava": [run] if current else []}],
            "totals": {"miles_target": 40, "miles_planned": 40,
                       "miles_run": self.current_miles if current else 40},
        }


class Studio251StoredGuidanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "guidance.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    @mock.patch.object(guidance_store.stimulus, "stored_history")
    @mock.patch.object(guidance_store.recovery, "recent")
    def test_stored_data_produces_and_remembers_read_only_guidance(self, recent, stored):
        recent.return_value = [{"day": "2026-12-15", "answer": "I feel good", "read": "good", "where": ""}]
        stored.return_value = {"history": {"windows": {7: {"run": {"sessions": 2}}}}}
        plan = FakePlan()
        first = guidance_store.current(self.db, self.user, plan, date(2026, 12, 15))
        second = guidance_store.current(self.db, self.user, FakePlan(), date(2026, 12, 15))
        self.assertEqual("progress", first["decision"])
        self.assertFalse(first["automatic_plan_change"])
        self.assertEqual(first["decision_id"], second["decision_id"])
        count = self.db.connect().execute("SELECT COUNT(*) FROM tr_guidance_history").fetchone()[0]
        self.assertEqual(1, count)
        self.assertEqual(4, len(plan.calls))

    @mock.patch.object(guidance_store.stimulus, "stored_history", side_effect=RuntimeError("not ready"))
    @mock.patch.object(guidance_store.recovery, "recent", return_value=[])
    def test_missing_recovery_and_stimulus_stays_conservative(self, _recent, _stored):
        result = guidance_store.build(self.db, self.user, FakePlan(), date(2026, 12, 15))
        self.assertEqual(("maintain", "low"), (result["decision"], result["confidence"]))
        self.assertIn("recovery_feedback", result["missing"])
        self.assertIn("stimulus_v1", result["missing"])

    def test_optional_guidance_failures_do_not_take_down_overview(self):
        broken_plan = mock.Mock()
        broken_plan.week_view.side_effect = RuntimeError("plan unavailable")
        self.assertIsNone(guidance_store.safe_current(
            self.db, self.user, broken_plan, date(2026, 12, 15)))

        with mock.patch.object(guidance_store, "current", side_effect=RuntimeError("history unavailable")):
            self.assertIsNone(guidance_store.safe_current(
                self.db, self.user, FakePlan(), date(2026, 12, 15)))

        with mock.patch.object(guidance_store.recovery, "recent", side_effect=RuntimeError("unavailable")):
            self.assertEqual([], guidance_store.safe_recovery(self.db, self.user))


if __name__ == "__main__":
    unittest.main()
