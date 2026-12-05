"""The last answer on a Studio report starts it (docs/answer_restarts_plan.md, "Decided")."""

import unittest
from unittest import mock

from apps.issues import routes


class AnswerStartsReportTests(unittest.TestCase):
    def run_it(self, saved, report=None, unlocked=False, result=None):
        store = mock.Mock()
        store.report.return_value = report
        with mock.patch.object(routes, "store", return_value=store), \
                mock.patch.object(routes, "start_report", return_value=result or {"started": True}) as start, \
                mock.patch("core.memory.store.UNLOCKED") as lock:
            lock.get.return_value = unlocked
            return routes._start_after_last_answer(saved), start

    def test_last_answer_starts_the_report(self):
        out, start = self.run_it({"report_id": 5, "left_on_report": 0},
                                 {"id": 5, "status": "in_progress", "blocked_by": []})
        start.assert_called_once_with(5)
        self.assertTrue(out["started"])

    def test_other_questions_left_starts_nothing(self):
        out, start = self.run_it({"report_id": 5, "left_on_report": 2})
        start.assert_not_called()
        self.assertFalse(out["started"])

    def test_unlocked_blocked_or_done_start_nothing(self):
        open_report = {"id": 5, "status": "in_progress", "blocked_by": []}
        for report, unlocked in ((open_report, True),
                                 ({"id": 5, "status": "in_progress", "blocked_by": [3]}, False),
                                 ({"id": 5, "status": "done", "blocked_by": []}, False)):
            out, start = self.run_it({"report_id": 5, "left_on_report": 0}, report, unlocked)
            start.assert_not_called()
            self.assertFalse(out["started"])

    def test_queued_counts_and_errors_never_raise(self):
        out, _ = self.run_it({"report_id": 5, "left_on_report": 0},
                             {"id": 5, "status": "open", "blocked_by": []}, result={"queued": True})
        self.assertTrue(out["queued"])
        store = mock.Mock()
        store.report.side_effect = RuntimeError("boom")
        with mock.patch.object(routes, "store", return_value=store):
            out = routes._start_after_last_answer({"report_id": 5, "left_on_report": 0})
        self.assertFalse(out["started"])


if __name__ == "__main__":
    unittest.main()
