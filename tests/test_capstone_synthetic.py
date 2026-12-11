"""Synthetic validation cases for the capstone's frozen effort methodology.

These traces contain no workout data.  They exercise the signed-off v13 detector
and the existing elevation-aware leg-load layer without fitting new thresholds.
"""

import unittest

from apps.trainer import capstone_v13, legload, speed


EASY_MPS = 3.0


def synthetic_trace(segments, uphill=None):
    """Return one-second time, speed, distance, and altitude series.

    ``segments`` is ``[(seconds, metres_per_second), ...]``.  ``uphill`` is an
    optional set of segment indexes whose altitude rises at an 8% grade.
    """
    uphill = uphill or set()
    times, speeds, distances, altitudes = [], [], [], []
    elapsed = 0
    distance = altitude = 0.0
    for segment_index, (seconds, metres_per_second) in enumerate(segments):
        for _ in range(seconds):
            times.append(elapsed)
            speeds.append(metres_per_second)
            distances.append(distance)
            altitudes.append(altitude)
            elapsed += 1
            distance += metres_per_second
            if segment_index in uphill:
                altitude += metres_per_second * 0.08
    return times, speeds, distances, altitudes


class SyntheticEffortDetectionTests(unittest.TestCase):
    def detect(self, segments):
        times, speeds, distances, _ = synthetic_trace(segments)
        return capstone_v13.find_efforts(times, speeds, distances, EASY_MPS)[0]

    def test_hard_repetitions_are_detected_and_easy_running_is_not(self):
        segments = [(600, EASY_MPS)] + [(80, 5.0), (90, 2.4)] * 4 + [(300, EASY_MPS)]
        efforts = self.detect(segments)

        self.assertEqual([effort["kind"] for effort in efforts], ["400"] * 4)
        self.assertEqual([effort["seconds"] for effort in efforts], [80] * 4)
        self.assertEqual(self.detect([(1200, EASY_MPS)]), [])

    def test_strides_are_separate_short_efforts(self):
        segments = [(600, EASY_MPS)] + [(20, 5.4), (60, 2.4)] * 6 + [(300, EASY_MPS)]
        efforts = self.detect(segments)

        self.assertEqual([effort["kind"] for effort in efforts], ["stride"] * 6)
        self.assertTrue(all(6 <= effort["seconds"] <= 30 for effort in efforts))
        self.assertEqual(legload.score(efforts, EASY_MPS)["longest_set"], 6)

    def test_uphill_effort_keeps_grade_and_gets_flat_equivalent_credit(self):
        segments = [(600, EASY_MPS), (20, 5.4), (300, EASY_MPS)]
        times, speeds, distances, altitudes = synthetic_trace(segments, uphill={1})
        efforts, _ = capstone_v13.find_efforts(times, speeds, distances, EASY_MPS)
        speed.add_grades(efforts, times, speeds, altitudes)

        self.assertEqual(len(efforts), 1)
        self.assertGreaterEqual(efforts[0]["grade"], speed.HILL_GRADE)
        hill_load = legload.effort_load(efforts[0], EASY_MPS)
        flat_load = legload.effort_load(dict(efforts[0], grade=0), EASY_MPS)
        self.assertGreater(hill_load, flat_load)

    def test_six_second_burst_is_kept_but_shorter_spike_is_rejected(self):
        burst = self.detect([(600, EASY_MPS), (6, 6.0), (300, EASY_MPS)])
        spike = self.detect([(600, EASY_MPS), (5, 6.0), (300, EASY_MPS)])

        self.assertEqual(len(burst), 1)
        self.assertEqual((burst[0]["kind"], burst[0]["seconds"]), ("stride", 6))
        self.assertEqual(legload.score(burst, EASY_MPS)["fast_seconds"], 6)
        self.assertEqual(spike, [])


if __name__ == "__main__":
    unittest.main()
