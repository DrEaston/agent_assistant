"""Waiting is durable and wakes only when its dependency changes (Studio #219)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import builds as chat_builds
from core.chat import lanes
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class WaitingStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "waiting.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=lambda _build: None,
                                         pr_state=lambda _work: "open")
        self.studio = StudioStore(self.db)
        self.studio._conn()  # Studio's additive ordering and requirement tables are made on first use.

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, status="open", requirements=()):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id, status) VALUES ('t', 'x', 1, ?)",
            (status,))
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, requirements)
        return cur.lastrowid

    def start(self, report):
        return self.builds.start(self.chats.create("work")["id"], "work", report_id=report, area="builds")

    def test_studio_219_watching_prerequisite_still_blocks_and_is_recorded(self):
        prerequisite = self.report("watching")
        dependent = self.report()
        build = self.start(dependent)
        self.builds.update(build["id"], reply=f"This waits on Studio #{prerequisite}.")
        self.builds.remember_report_state(build["id"])

        self.assertEqual(self.builds._row(build["id"])["outcome"], "blocked_on_report")
        self.assertFalse(self.builds.report_eligible(dependent))
        after = self.db.connect().execute(
            "SELECT after_json FROM studio_report_order WHERE report_id = ?", (dependent,)).fetchone()[0]
        self.assertIn(str(prerequisite), after)

        self.db.connect().execute("UPDATE app_feedback_reports SET status = 'done' WHERE id = ?", (prerequisite,))
        self.db._commit()
        self.assertTrue(self.builds.report_eligible(dependent))

    def test_studio_219_blocked_report_does_not_retry_just_because_an_hour_passed(self):
        prerequisite = self.report()
        dependent = self.report()
        build = self.start(dependent)
        self.builds.update(build["id"], reply=f"Blocked on Studio #{prerequisite}.")
        self.builds._conn().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                                    (time.time() - 86400, build["id"]))
        self.db._commit()
        self.assertFalse(self.builds.report_eligible(dependent))

    def test_studio_219_changed_request_wakes_blocked_report(self):
        prerequisite = self.report()
        dependent = self.report()
        build = self.start(dependent)
        self.builds.update(build["id"], reply=f"Blocked on Studio #{prerequisite}.")
        self.assertFalse(self.builds.report_eligible(dependent))

        self.db.connect().execute(
            "UPDATE app_feedback_reports SET raw_feedback = 'The request now has a different path.' WHERE id = ?",
            (dependent,))
        self.db._commit()
        self.assertTrue(self.builds.report_eligible(dependent))

    def test_studio_219_answer_wakes_blocked_report(self):
        prerequisite = self.report()
        dependent = self.report()
        build = self.start(dependent)
        self.builds.update(build["id"], reply=f"Blocked on Studio #{prerequisite}.")
        self.assertFalse(self.builds.report_eligible(dependent))

        question = self.studio.ask(dependent, "Which route should this use?")
        self.studio.answer(question["id"], "Use the route that does not need the prerequisite.")
        self.assertTrue(self.builds.report_eligible(dependent))

    def test_studio_219_studio_and_picker_agree_that_watching_is_not_done(self):
        prerequisite = self.report("watching")
        dependent = self.report()
        self.studio.set_order(dependent, after=[prerequisite])
        self.assertEqual(self.studio.report(dependent)["blocked_by"], [prerequisite])
        self.assertFalse(self.builds._report_done(prerequisite))

        self.db.connect().execute("UPDATE app_feedback_reports SET status = 'done' WHERE id = ?", (prerequisite,))
        self.db._commit()
        self.assertEqual(self.studio.report(dependent)["blocked_by"], [])
        self.assertTrue(self.builds._report_done(prerequisite))

    def _stopped_with_pr(self, report, outcome, verdict):
        from core.coordination import pr_reviews
        conn = self.db.connect()
        conn.executescript(pr_reviews.SCHEMA)
        build = self.start(report)
        self.builds._set(build["id"], status="stopped", outcome=outcome, pull_request=584)
        conn.execute("INSERT INTO dieter_pr_risk (pr, head_sha, risk, created_at) VALUES (584, 'abc1234', 'high', ?)",
                     (time.time(),))
        if verdict:
            conn.execute("INSERT INTO dieter_pr_reviews (pr, head_sha, reviewer_role, verdict, created_at) "
                         "VALUES (584, 'abc1234', 'duet', ?, ?)", (verdict, time.time()))
        self.db._commit()
        return build

    def test_studio_219_quiet_worker_on_a_failed_review_queues_the_correction(self):
        report = self.report("in_progress")
        self._stopped_with_pr(report, chat_builds.LEASE_LOST, "fail")
        self.assertTrue(self.builds.report_eligible(report))

    def test_studio_219_stopped_pr_waiting_on_review_is_left_alone(self):
        report = self.report("in_progress")
        self._stopped_with_pr(report, chat_builds.LEASE_LOST, None)
        self.assertFalse(self.builds.report_eligible(report))

    def test_studio_219_build_curtis_stopped_stays_stopped(self):
        report = self.report("in_progress")
        self._stopped_with_pr(report, "", "fail")
        self.assertFalse(self.builds.report_eligible(report))

    def test_studio_219_next_phase_ready_is_immediately_eligible(self):
        report = self.report()
        build = self.start(report)
        self.builds.update(build["id"], reply="The next phase is ready to start.")
        self.assertTrue(self.builds.report_eligible(report))

    def test_studio_219_unchanged_project_wait_has_no_daily_retry(self):
        project = self.db.add_project("Waiting project")
        self.builds.start_idle_project(project, "Waiting project")
        build = self.builds._latest_for("project_id", project)
        self.builds.update(build["id"], reply="There is nothing to build while this waits on another agent.")
        self.builds.remember_project_state(build["id"])
        self.builds._conn().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                                    (time.time() - 2 * 86400, build["id"]))
        self.db._commit()
        self.assertFalse(self.builds.project_eligible(project))

        self.db.add_note(project, "The dependency changed.")
        self.assertTrue(self.builds.project_eligible(project))

    def test_studio_219_duet_cannot_claim_pc_work(self):
        report = self.report(requirements=["pc_repo"])
        self.studio.set_builder_lane(report, lanes.CLAUDE_DUET)
        build = self.start(report)
        with mock.patch.object(self.builds, "_duet_credit_until", return_value=time.time() + 86400):
            self.assertIsNone(self.builds.duet_claim("duet-worker"))
        self.assertEqual(self.builds._row(build["id"])["status"], "queued")


if __name__ == "__main__":
    unittest.main()
