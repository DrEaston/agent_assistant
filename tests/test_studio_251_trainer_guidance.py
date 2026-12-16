import unittest

from apps.trainer.guidance import recommend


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


if __name__ == "__main__":
    unittest.main()
