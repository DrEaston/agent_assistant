"""Regression coverage for Studio #230: incomplete durations must not break Studio Now."""

import unittest

from core import backlog


class Studio230ForecastTests(unittest.TestCase):
    def test_studio_230_incomplete_build_durations_are_ignored(self):
        reports = [{"id": 230, "title": "Health", "area": "Assistant"}]
        samples = {"claude": [None, "", 20, 40, 60], "codex": [None]}

        result = backlog.build(reports, [], samples, {"claude": 1, "codex": 0})

        row = result["forecast"]["order"][0]
        self.assertEqual(40, row["minutes"])
        self.assertFalse(row["estimated"])


if __name__ == "__main__":
    unittest.main()
