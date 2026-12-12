"""Studio #190: the capstone portfolio narrative, rebuilt from stored watch data (apps/trainer/capstone_narrative.py)."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import capstone_narrative as narrative, speed, sprint_load, strava
from database import Database
from scripts import check_public_files
from tests.test_studio_189 import BESTS, EASY, STRIDES, Studio189StoredTests

SYNTHETIC = {"ran": 2, "failed": 0, "names": ["test_strides_are_separate_short_efforts", "test_easy_is_quiet"]}


def result(**changes):
    base = {"version": narrative.VERSION, "through": "2026-12-12", "races_used": True,
            "coverage": {"run": {"sessions": 5, "basis": {"speed": 5}, "missing": {"neuromuscular": 1}}},
            "correlations": [{"modality": "run", "measure": "leg_load", "dimension": "severe", "sessions": 5,
                              "r": 0.9, "interval": narrative.interval(0.9, 5)},
                             {"modality": "run", "measure": "leg_load", "dimension": "neuromuscular", "sessions": 4,
                              "r": -0.2, "interval": narrative.interval(-0.2, 4)}],
            "scatter": {"severe": [(1.0, 10.0), (2.0, 19.0), (3.0, 33.0)], "neuromuscular": [(5.0, 1.0)]},
            "sprint_load": narrative.sprint_summary([]), "sprint_load_stale": False, "synthetic": SYNTHETIC}
    return {**base, **changes}


class Studio190NarrativeTests(unittest.TestCase):
    def test_studio_190_template_is_safe_to_commit_and_has_every_placeholder(self):
        text = narrative.TEMPLATE.read_text(encoding="utf-8")
        self.assertIsNone(check_public_files.reason("docs/capstone_narrative.md", text.encode()))
        for key in ("built", "through", "data", "synthetic", "correlations", "sprint_load", "charts", "missing"):
            self.assertIn("{{" + key + "}}", text)

    def test_studio_190_render_fills_sample_sizes_intervals_and_keeps_strava_as_history(self):
        text = narrative.render(result(), built="2026-12-12")
        self.assertTrue(text.startswith(f"<!-- {narrative.MARKER} -->"))
        self.assertNotIn("{{", text)
        self.assertNotIn("Rebuild everything with one command", text)       # the template's intro is left out
        self.assertIn("| run | frozen leg load | severe | 5 | 0.9 |", text)
        self.assertIn("2 of 2 synthetic cases passed", text)
        self.assertIn("1 of 5 run sessions have no neuromuscular value", text)
        self.assertIn("## Earlier exploratory history", text)
        self.assertIn("Zepp-era files are not imported yet", text)

    def test_studio_190_interval_is_fisher_z_and_needs_four_pairs(self):
        low, high = narrative.interval(0.974, 27)
        self.assertLess(low, 0.974)
        self.assertLess(0.974, high)
        self.assertLess(high, 1)
        self.assertIsNone(narrative.interval(0.5, 3))
        self.assertIsNone(narrative.interval(None, 20))
        self.assertGreater(narrative.interval(0.5, 10)[1] - narrative.interval(0.5, 10)[0],
                           narrative.interval(0.5, 100)[1] - narrative.interval(0.5, 100)[0])

    def test_studio_190_every_written_file_is_marked_private(self):
        folder = narrative.write(result(), Path(tempfile.mkdtemp()) / "out")
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(names, ["correlations.svg", "narrative.md", "results.json", "sessions.svg",
                                 "severe_vs_leg_load.svg"])                     # 1 neuromuscular pair: no scatter
        for path in folder.iterdir():
            self.assertEqual(check_public_files.reason(f"docs/{path.name}", path.read_bytes()),
                             "it's marked as a generated private result")

    def test_studio_190_synthetic_checks_run_the_frozen_detector_tests(self):
        found = narrative.synthetic_checks()
        self.assertEqual(found["failed"], 0)
        self.assertGreaterEqual(found["ran"], 4)
        self.assertIn("error", narrative.synthetic_checks("tests.no_such_module"))


class Studio190StoredTests(unittest.TestCase):
    setUp = Studio189StoredTests.setUp
    add = Studio189StoredTests.add

    def test_studio_190_build_uses_watch_runs_only_and_leaves_the_database_alone(self):
        for i in range(5):
            self.add(f"c{i}", f"2026-12-0{i + 1}", STRIDES if i % 2 else EASY)
        self.add("s1", "2026-12-06", STRIDES, source="strava")
        sprint_load.rebuild(self.db, self.user)
        before = self.db.connect().execute("SELECT COUNT(*) FROM tr_run_speed").fetchone()[0]
        got = narrative.build(self.db, self.user, through="2026-12-10", races={}, synthetic=SYNTHETIC)
        self.assertEqual(got["coverage"]["run"]["sessions"], 5)
        self.assertEqual(got["sprint_load"]["runs"], 5)
        self.assertFalse(got["sprint_load_stale"])
        self.assertTrue(all(r["sessions"] <= 5 for r in got["correlations"]))
        self.assertEqual(self.db.connect().execute("SELECT COUNT(*) FROM tr_run_speed").fetchone()[0], before)
        self.assertNotIn("{{", narrative.render(got))

    def test_studio_190_empty_database_still_renders(self):
        got = narrative.build(self.db, self.user, through="2026-12-10", races={}, synthetic=SYNTHETIC)
        self.assertEqual(got["coverage"], {})
        text = narrative.render(got)
        self.assertIn("No eligible watch sessions", text)
        self.assertIn("No sprint-load rows are stored yet", text)


if __name__ == "__main__":
    unittest.main()
