"""Ask Dieter's training answers (Studio #58, #59): a pace can be scored exactly, and the chat notes ask for a
coach-like answer and two scored options when a workout would go over the limit."""

import unittest


class PaceScoringTests(unittest.TestCase):
    def test_studio_059_a_named_pace_is_scored_exactly(self):
        from apps.trainer import connector
        sets = connector._with_paces([{"reps": 4, "metres": 1200, "intensity": "feel", "pace": "5:20"},
                                      {"reps": 4, "metres": 800, "intensity": "feel", "pace": "5:30/mi"},
                                      {"reps": 2, "metres": 1000, "intensity": "feel", "seconds": 200, "pace": "5:00"}],
                                     "mi")
        self.assertEqual(sets[0]["seconds"], round(320 * 1200 / 1609.344, 1))   # 238.6
        self.assertEqual(sets[1]["seconds"], round(330 * 800 / 1609.344, 1))    # 164.0
        self.assertEqual(sets[2]["seconds"], 200)                               # his own time wins
        self.assertNotIn("pace", sets[0])
        self.assertEqual(connector._with_paces([{"reps": 1, "metres": 1000, "pace": "3:20"}], "km")[0]["seconds"], 200)
        with self.assertRaises(connector.ToolError):
            connector._with_paces([{"reps": 1, "metres": 1000, "pace": "fast"}], "mi")

    def test_studio_058_training_answers_lead_with_a_coach_like_recommendation(self):
        from apps.trainer import connector
        notes = connector.CHAT_NOTES
        for must in ("recommendation first", "exactly two options", "is the pace fixed", "own estimate",
                     "one phone screen"):
            self.assertIn(must, notes)

    def test_studio_350_run_intake_is_a_short_acknowledgment_without_duplicate_questions(self):
        from apps.trainer import connector
        notes = connector.CHAT_NOTES
        for must in ("transactional", "short sentence", "every supplied field", "at most one concise follow-up",
                     "field he already supplied", "sharp, getting worse or changing how he runs"):
            self.assertIn(must, notes)
        self.assertIn("analysis or coaching", notes)


if __name__ == "__main__":
    unittest.main()
