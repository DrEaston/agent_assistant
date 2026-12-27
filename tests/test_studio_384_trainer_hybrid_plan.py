import unittest
from pathlib import Path

from apps.trainer import multiweek, plan


class Studio384TrainerHybridPlanTest(unittest.TestCase):
    def test_proven_peak_uses_fast_rebuild_then_conservative_progression(self):
        draft = multiweek.draft(
            start="2026-12-28", goal="April 5K", race_date="2027-04-03",
            baseline_miles=19, trailing_4=19, trailing_12=30, proven_peak=39.6,
            available_days=plan.DAYS, profile="5k_10k", weeks="auto",
        )
        targets = [week["target_miles"] for week in draft["weeks"]]
        self.assertEqual(len(targets), 14)
        self.assertGreaterEqual(max(targets), 42)
        self.assertLessEqual(max(targets), 44.5)
        self.assertTrue(all(targets[i] < targets[i + 1] for i in (0, 1)))
        self.assertEqual(draft["peak_miles"], 44.4)

        explicit = multiweek.draft(
            start="2026-12-28", goal="April 5K", race_date="2027-04-03",
            baseline_miles=19, trailing_4=19, trailing_12=30, proven_peak=39.6, peak_miles=49,
            available_days=plan.DAYS, profile="5k_10k", weeks="auto",
        )
        self.assertEqual(explicit["peak_miles"], 49.0)

    def test_bike_offset_preserves_done_and_primary_quality(self):
        sessions = [
            {"id": 1, "kind": "easy", "miles": 5.0, "status": "done", "details": "Done", "strides": 0},
            {"id": 2, "kind": "workout", "miles": 6.0, "status": "planned", "title": "Primary", "details": "A", "strides": 0},
            {"id": 3, "kind": "long", "miles": 10.0, "status": "planned", "title": "Long", "details": "B", "strides": 0},
            {"id": 4, "kind": "workout", "miles": 5.0, "status": "planned", "title": "Secondary", "details": "C", "strides": 0},
            {"id": 5, "kind": "easy", "miles": 4.0, "status": "planned", "title": "Easy", "details": "D", "strides": 4},
        ]
        changed = multiweek.apply_bike_offset(
            sessions, run_offset_pct=20, bike_threshold=True, bike_note="40 mile ride")
        self.assertEqual(changed[0], sessions[0])
        self.assertEqual(changed[1]["kind"], "workout")
        self.assertEqual(changed[2]["miles"], 8.0)
        self.assertEqual((changed[3]["kind"], changed[3]["strides"]), ("easy", 4))
        self.assertEqual(changed[4]["miles"], 3.0)

    def test_ride_load_maintains_aerobic_target_without_inflating_run_miles(self):
        result = multiweek.weekly_adaptation(
            completed_miles=32, planned_miles=40, current_target=40,
            ride_aerobic_minutes=120, ride_threshold_minutes=18,
        )
        self.assertEqual((result["decision"], result["suggested_target"]), ("maintain", 40.0))
        self.assertIn("Bike threshold", result["reason"])

    def test_mobile_blueprint_and_bike_forms_are_explicit(self):
        root = Path(__file__).parents[1]
        blueprint = (root / "apps/trainer/templates/trainer_multiweek.html").read_text(encoding="utf-8")
        week = (root / "apps/trainer/templates/trainer_week.html").read_text(encoding="utf-8")
        self.assertIn('class="card flush table-scroll"', blueprint)
        self.assertIn('class="data-table macrocycle-table sticky-first"', blueprint)
        self.assertIn('name="run_offset_pct"', blueprint)
        self.assertIn('/apps/trainer/week/bike-offset', week)
        self.assertIn("Nothing changes unless you apply it", week)


if __name__ == "__main__":
    unittest.main()
