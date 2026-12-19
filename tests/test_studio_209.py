"""Studio #209: the shared backlog and rolling forecast."""
import unittest

from core import backlog, now as core_now


def report(i, **kw):
    base = {"id": i, "title": f"R{i}", "status": "open", "priority": "normal", "blocked_by": [], "open_questions": 0,
            "area": f"Area{i}", "execution_requirements": [], "builder_lane": ""}
    base.update(kw)
    return base


SAMPLES = {"claude": [30, 40, 50], "codex": [20, 20, 20], "antigravity": [25, 25, 25]}


class Studio209BacklogTests(unittest.TestCase):
    def test_studio_209_work_is_sorted_once_with_a_reason(self):
        reports = [report(1), report(2, blocked_by=[1]), report(3, status="waiting"), report(4, status="watching"),
                   report(5, open_questions=1), report(6)]
        result = backlog.classify(reports, running_report_ids=[6])
        kinds = {i["id"]: i["kind"] for i in result["items"]}
        self.assertEqual({1: "ready", 2: "waiting", 3: "blocked", 4: "watching", 5: "blocked", 6: "running"}, kinds)
        self.assertEqual(6, sum(result["counts"].values()))
        self.assertEqual("waiting on #1", next(i for i in result["items"] if i["id"] == 2)["reason"])

    def test_studio_209_lanes_follow_eligibility(self):
        self.assertEqual(["codex"], backlog.lanes_for(report(1, execution_requirements=["pc_repo"])))
        self.assertEqual(["claude", "codex"], backlog.lanes_for(report(1)))
        self.assertEqual(["antigravity"], backlog.lanes_for(report(1, builder_lane="antigravity")))

    def test_studio_281_antigravity_is_named_but_not_scheduled_without_known_availability(self):
        data = backlog.build([report(1, builder_lane="antigravity")], [], SAMPLES,
                             {"claude": 1, "codex": 1, "antigravity": None})
        row = data["forecast"]["order"][0]
        self.assertEqual(["Antigravity"], row["lanes"])
        self.assertIsNone(row["lane"])
        self.assertEqual("duration unknown", row["estimate"])


class Studio209ForecastTests(unittest.TestCase):
    def order(self, reports, samples=SAMPLES, free=None, running=()):
        free = {"claude": 1, "codex": 0} if free is None else free
        return backlog.build(reports, running, samples, free)["forecast"]["order"]

    def test_studio_209_no_time_without_enough_observed_builds(self):
        rows = self.order([report(1)], samples={"claude": [30, 40], "codex": []})
        self.assertEqual(0, rows[0]["start_minutes"])
        self.assertTrue(rows[0]["estimated"])

    def test_studio_209_no_time_without_known_capacity(self):
        rows = backlog.build([report(1)], [], SAMPLES, None)["forecast"]["order"]
        self.assertEqual(40, rows[0]["minutes"])

    def test_studio_209_priority_reorders(self):
        rows = self.order([report(1), report(2, priority="high")])
        self.assertEqual([2, 1], [r["id"] for r in rows])

    def test_studio_209_same_area_builds_run_one_after_another(self):
        rows = self.order([report(1, area="X"), report(2, area="X")], free={"claude": 2, "codex": 0})
        self.assertEqual([0, 40], [r["start_minutes"] for r in rows])

    def test_studio_209_different_areas_share_free_lanes(self):
        rows = self.order([report(1), report(2)], free={"claude": 2, "codex": 0})
        self.assertEqual([0, 0], [r["start_minutes"] for r in rows])

    def test_studio_209_a_build_starts_after_the_one_it_waits_on(self):
        rows = self.order([report(1), report(2, blocked_by=[1])], free={"claude": 2, "codex": 0})
        self.assertEqual([1, 2], [r["id"] for r in rows])
        self.assertEqual(40, rows[1]["start_minutes"])

    def test_studio_209_running_work_is_counted_once_and_not_forecast(self):
        data = backlog.build([report(1), report(2)], [1], SAMPLES, {"claude": 1, "codex": 0})
        self.assertEqual(1, data["counts"]["running"])
        self.assertEqual([2], [r["id"] for r in data["forecast"]["order"]])

    def test_studio_209_waiting_on_you_is_not_forecast(self):
        rows = self.order([report(1, status="waiting"), report(2)])
        self.assertEqual([2], [r["id"] for r in rows])

    def test_studio_209_now_screen_carries_the_backlog(self):
        data = core_now.build_now(builds=[], for_you=[], questions=[], startables=[], reports=[report(1)],
                                  duration_samples=SAMPLES)
        self.assertEqual(1, data["backlog"]["counts"]["ready"])


if __name__ == "__main__":
    unittest.main()


class ForecastChartTests(unittest.TestCase):
    def test_chart_uses_estimates_until_times_are_known(self):
        from core import backlog as b
        reports = [{"id": 1, "title": "A", "area": "x"}, {"id": 2, "title": "B", "area": "y"}]
        estimated = b.build(reports, [], {}, {"claude": 1})
        self.assertTrue(estimated["forecast"]["chart"]["lanes"][0]["bars"][0]["estimated"])
        got = b.build(reports, [], {"claude": [10, 10, 10]}, {"claude": 1})
        ch = got["forecast"]["chart"]
        self.assertEqual([l["name"] for l in ch["lanes"]], ["Claude"])
        self.assertEqual(len(ch["lanes"][0]["bars"]), 2)
