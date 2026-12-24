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
        conn = self.db.connect()
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS dieter_pr_risk (pr INTEGER, head_sha TEXT, risk TEXT, created_at REAL);"
            "CREATE TABLE IF NOT EXISTS dieter_pr_reviews (pr INTEGER, head_sha TEXT, reviewer_role TEXT, verdict TEXT, created_at REAL);"
        )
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

    def test_studio_303_merged_steps_skip_loop_cap_but_hard_ceiling_holds(self):
        report = self.report("in_progress")
        for number in range(10):
            build = self.start(report)
            self.builds.update(build["id"], reply=f"Merged pull request #{700 + number}.",
                               pull_request=700 + number)
            self.builds._set(build["id"], github_pr_state="merged", github_merge_sha=f"sha-{number}")
            if number < 9:
                self.assertEqual(self.builds.report_wait_reason(report, live=False), "")
        self.assertIn("hard safety ceiling", self.builds.report_wait_reason(report, live=False))

    def test_studio_303_two_non_progress_builds_trip_loop_cap(self):
        report = self.report("in_progress")
        for _ in range(2):
            build = self.start(report)
            self.builds.update(build["id"], reply="No pull request was merged.")
        self.assertEqual(self.builds.report_wait_reason(report, live=False),
                         "had 2 non-progress builds today; it waits until tomorrow")

    def test_studio_303_plan_limit_does_not_consume_non_progress_cap(self):
        report = self.report("in_progress")
        for _ in range(2):
            build = self.start(report)
            self.builds._set(build["id"], status="failed", plan_limit=1)
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_373_review_does_not_consume_report_build_limits(self):
        report = self.report("in_progress")
        now = time.time()
        review = self.builds.record_duet_review(
            self.chats.create("review")["id"], report, "duet-reviewer", "Review passed.", now - 60, now)
        build = self.start(report)
        self.builds.update(build["id"], reply="No pull request was merged.")
        self.builds._set(build["id"], outcome="nothing_to_build")

        self.assertEqual(review["outcome"], "checked")
        self.assertEqual(self.builds._report_non_progress_count(report), 1)
        self.assertEqual(self.builds._recent_empty("report_id", report), 1)
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_373_reviews_do_not_consume_hard_daily_ceiling(self):
        report = self.report("in_progress")
        now = time.time()
        for number in range(chat_builds.REPORT_MAX_PER_DAY):
            self.builds.record_duet_review(
                self.chats.create(f"review {number}")["id"], report, f"duet-reviewer-{number}",
                "Review passed.", now - 60, now)

        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_303_no_code_project_reply_cools_down_until_state_changes(self):
        project = self.db.add_project("No-code project")
        self.builds.start_idle_project(project, "No-code project")
        build = self.builds._latest_for("project_id", project)
        self.builds.update(build["id"], reply="Nothing needs code right now.")
        self.builds.remember_project_state(build["id"])
        self.assertFalse(self.builds.project_eligible(project))

        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at = ? WHERE id = ?",
                                    (time.time() - 25 * 3600, build["id"]))
        self.db._commit()
        self.assertTrue(self.builds.project_eligible(project))

        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at = ? WHERE id = ?",
                                    (time.time(), build["id"]))
        self.db.add_note(project, "A new project note changes the work.")
        self.assertTrue(self.builds.project_eligible(project))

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

    # Criterion 4: Now shows each waiting item with what it waits for, from the picker's own rule.

    def test_studio_219_open_pull_request_gives_a_reason_and_holds_the_report(self):
        report = self.report("in_progress")
        build = self.start(report)
        self.builds.update(build["id"], reply="Opened pull request #600.", pull_request=600)
        reason = self.builds.report_wait_reason(report)
        self.assertEqual(reason, "pull request #600 waits for review or merge")
        self.assertFalse(self.builds.report_eligible(report))

    def test_studio_219_now_reads_the_recorded_state_without_asking_github(self):
        report = self.report("in_progress")
        build = self.start(report)
        self.builds.update(build["id"], reply="Opened pull request #600.", pull_request=600)
        asked = []
        self.builds.pr_state = lambda work: asked.append(work) or "open"
        self.assertEqual(self.builds.report_wait_reason(report, live=False),
                         "waiting to hear from GitHub about pull request #600")
        self.builds._set(build["id"], github_pr_state="merged")
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")
        self.assertEqual(asked, [])

    def test_studio_219_stopped_build_with_open_pr_says_why(self):
        report = self.report("in_progress")
        self._stopped_with_pr(report, chat_builds.LEASE_LOST, None)
        self.assertEqual(self.builds.report_wait_reason(report), "pull request #584 from a stopped build is still open")

    def test_studio_219_blocked_report_names_what_it_waits_on(self):
        prerequisite = self.report("watching")
        dependent = self.report()
        build = self.start(dependent)
        self.builds.update(build["id"], reply=f"This waits on Studio #{prerequisite}.")
        self.builds.remember_report_state(build["id"])
        self.assertEqual(self.builds.report_wait_reason(dependent), f"waiting on #{prerequisite} to be done")

    def test_studio_219_reason_and_picker_always_agree(self):
        cases = []
        fresh = self.report()
        cases.append(fresh)
        replied = self.report()
        self.builds.update(self.start(replied)["id"], reply="The next phase is ready to start.")
        cases.append(replied)
        with_pr = self.report()
        self.builds.update(self.start(with_pr)["id"], reply="Opened it.", pull_request=601)
        cases.append(with_pr)
        running = self.report()
        self.start(running)
        cases.append(running)
        for report in cases:
            self.assertEqual(self.builds.report_eligible(report), not self.builds.report_wait_reason(report), report)
        self.assertTrue(self.builds.report_eligible(fresh))
        self.assertFalse(self.builds.report_eligible(running))

    def test_studio_219_now_shows_a_held_report_with_its_reason_not_as_next(self):
        from core import backlog
        reports = [{"id": 1, "title": "Held", "status": "open"}, {"id": 2, "title": "Free", "status": "open"}]
        result = backlog.build(reports, (), {}, {"claude": 1, "codex": 1},
                               {1: "pull request #600 waits for review or merge"})
        kinds = {i["id"]: (i["kind"], i["reason"]) for i in result["items"]}
        self.assertEqual(kinds[1], ("held", "pull request #600 waits for review or merge"))
        self.assertEqual(kinds[2], ("ready", "ready"))
        self.assertEqual(result["counts"]["held"], 1)
        forecast_ids = {i["id"] for i in result["forecast"]["order"]}
        self.assertIn(2, forecast_ids)
        self.assertNotIn(1, forecast_ids)

    def test_studio_219_now_asks_only_reports_nothing_else_explains(self):
        from apps.issues import routes
        asked = []

        class FakeBuilds:
            def report_wait_reason(self, report_id, live=True):
                asked.append((report_id, live))
                return "a build of it is running" if report_id == 3 else ""

        waits = routes._report_waits(FakeBuilds(), [
            {"id": 1, "status": "open", "blocked_by": [9]}, {"id": 2, "status": "watching"},
            {"id": 3, "status": "open"}, {"id": 4, "status": "open"}])
        self.assertEqual(waits, {3: "a build of it is running"})
        self.assertEqual(asked, [(3, False), (4, False)])


if __name__ == "__main__":
    unittest.main()


class ProjectAndReportDedupeTests(unittest.TestCase):
    """Step 2 of #219's plan: a project step and a Studio report for the same work aren't both queued."""

    setUp, tearDown, report = WaitingStateTests.setUp, WaitingStateTests.tearDown, WaitingStateTests.report

    def project_build(self, request, status="queued", user_id=1, age=0):
        now = time.time() - age
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, project_id) "
            "VALUES (?, ?, ?, ?, ?, ?, 7)", (self.chats.create("project")["id"], user_id, request, status, now, now))
        self.db._commit()
        return cur.lastrowid

    def test_studio_219_a_step_names_reports_only_by_studio_or_report_number(self):
        self.assertEqual(chat_builds.studio_refs("Finish Studio #219, then report #12"), {219, 12})
        self.assertEqual(chat_builds.studio_refs("Studio report # 30"), {30})
        self.assertEqual(chat_builds.studio_refs("Merge PR #590 and issue #4"), set())

    def test_studio_219_project_step_naming_an_open_report_waits_for_it(self):
        from apps.assistant import project_builds

        projects = [{"id": 1, "note": "Build Studio #219's next phase"},
                    {"id": 2, "note": "Write the recovery summary"},
                    {"id": 3, "note": "Check report #12 once it ships"}]
        kept, held = project_builds.without_studio_work(projects, open_report_ids=[219])
        self.assertEqual([p["id"] for p in kept], [2, 3])  # #12 isn't open, so its project goes ahead
        self.assertIn("Studio #219", held[1])

    def test_studio_219_report_waits_while_a_project_step_does_its_work(self):
        report = self.report()
        build = self.project_build(f"Work on project #7. Selected action #3: finish Studio #{report}.")
        reason = self.builds.report_wait_reason(report, live=False)
        self.assertIn(f"build {build}", reason)
        self.assertFalse(self.builds.report_eligible(report))

        self.db.connect().execute("UPDATE dieter_chat_builds SET status = 'replied' WHERE id = ?", (build,))
        self.db._commit()
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_219_a_project_step_queued_for_hours_still_holds_the_report(self):
        # review 74: a queued project build that waited past STALE_SECONDS let a duplicate report build start
        report = self.report()
        build = self.project_build(f"Selected action: finish Studio #{report}.", age=6 * 3600)
        self.assertIn(f"build {build}", self.builds.report_wait_reason(report, live=False))

    def test_studio_219_a_silent_running_project_step_does_not_hold_the_report(self):
        report = self.report()
        self.project_build(f"Selected action: finish Studio #{report}.", status="working",
                           age=chat_builds.STALE_SECONDS + 60)
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_219_another_users_project_step_does_not_hold_the_report(self):
        # review 74: the query wasn't scoped to the report's owner
        report = self.report()
        self.project_build(f"Selected action: finish Studio #{report}.", user_id=2)
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")

    def test_studio_219_project_step_on_other_work_does_not_hold_a_report(self):
        report = self.report()
        self.project_build("Work on project #7. Selected action #3: tidy the recovery notes (PR #590).")
        self.assertEqual(self.builds.report_wait_reason(report, live=False), "")
