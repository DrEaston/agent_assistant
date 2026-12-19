"""Studio #261 deterministic retrospective aerobic validation."""

import unittest

from apps.trainer import aerobic_history


def activity(day, sport="run", source="coros", activity_id="a", duration=3600,
             covered=3600, aerobic=50):
    return {"day": day, "modality": sport, "source": source, "session_id": f"{source}-{activity_id}",
            "device_activity_id": activity_id, "duration_seconds": duration,
            "coverage_seconds": covered, "aerobic_minutes": aerobic}


class Studio261AerobicHistoryTests(unittest.TestCase):
    def test_complete_week_keeps_running_and_cycling_separate(self):
        out = aerobic_history.report([
            activity("2026-12-07", aerobic=50),
            activity("2026-12-09", sport="ride", source="fit", activity_id="b", duration=5400, aerobic=70),
        ], "2026-12-20", weeks=2)
        week = out["weeks"][0]
        self.assertEqual(week["sports"]["run"]["duration_minutes"], 60)
        self.assertEqual(week["sports"]["ride"]["duration_minutes"], 90)
        self.assertEqual(week["sports"]["run"]["steady_aerobic_minutes"], 50)
        self.assertEqual(out["version"], "aerobic-history-v1")
        self.assertEqual(out["units"]["duration_seconds"], "seconds")

    def test_missing_hr_or_stream_coverage_labels_uncertainty(self):
        rows = [activity("2026-12-07", covered=1200, aerobic=None)]
        run = aerobic_history.report(rows, "2026-12-20", weeks=2)["weeks"][0]["sports"]["run"]
        self.assertFalse(run["coverage_sufficient"])
        self.assertIsNone(run["steady_aerobic_minutes"])
        self.assertIn("one or more activities lack comparable aerobic evidence", run["uncertainty"])
        self.assertIn("stream coverage below 80%", run["uncertainty"])

    def test_duplicate_provider_copy_counts_once_and_strava_is_not_used_for_ai(self):
        rows = [activity("2026-12-07", source="coros"),
                activity("2026-12-07", source="fit"),
                activity("2026-12-08", source="strava", activity_id="restricted")]
        run = aerobic_history.report(rows, "2026-12-20", weeks=2)["weeks"][0]["sports"]["run"]
        self.assertEqual(run["activities"], 1)
        self.assertEqual(run["duration_minutes"], 60)

    def test_current_partial_and_empty_weeks_never_look_like_zero_evidence(self):
        out = aerobic_history.report([activity("2026-12-18")], "2026-12-18", weeks=2)
        empty, partial = out["weeks"]
        self.assertIsNone(empty["sports"]["run"]["steady_aerobic_minutes"])
        self.assertIn("no eligible activities; completeness cannot be established",
                      empty["sports"]["run"]["uncertainty"])
        self.assertFalse(partial["complete_week"])
        self.assertIn("partial calendar week", partial["sports"]["run"]["uncertainty"])

    def test_repeated_input_is_deterministic(self):
        rows = [activity("2026-12-07"), activity("2026-12-08", activity_id="b")]
        self.assertEqual(aerobic_history.report(rows, "2026-12-20", 2),
                         aerobic_history.report(list(reversed(rows)), "2026-12-20", 2))


if __name__ == "__main__":
    unittest.main()
