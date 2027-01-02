"""A PR recording a check does not make the next project action ready (Studio #521)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant.board import Board
from apps.assistant.repos import Repos
from core.chat import builds, project_waits
from core.chat.lab_store import LabStore
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class ProjectWaitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "wait.db"))
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.addCleanup(reset_current_user_id, set_current_user_id(1))
        self.enterContext(mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "test"}))
        self.states = {}
        self.b = builds.Builds(self.db, ChatStore(self.db), dispatch=lambda *a: None,
                               pr_state=lambda w: self.states.get((w["repo"], w["pull_request"]), "merged"))
        self.project = self.db.add_project("Test project")
        self.db.add_recommended_action(self.project, "Run next check")

    def finish(self, reply, pr=10, **kwargs):
        self.b.start_idle_project(self.project, "Test project", "Run next check", action_id=1)
        number = self.b._latest_for("project_id", self.project)["id"]
        self.b.update(number, reply=reply, pull_request=pr, **kwargs)
        self.db.add_note(self.project, "Own progress", source_build_id=number)
        Board(self.db).set_waiting(self.project, "claude", "Next step")
        self.b.remember_project_state(number)
        return number

    def test_merged_output_does_not_restart_an_unchanged_action_while_lab_busy(self):
        LabStore(self.db)._conn()
        self.conn.execute("INSERT INTO lab_runs(id,user_id,recipe,state) VALUES ('one',1,'test','running'),"
                          "('two',2,'test','running')")
        number = self.finish("Opened PR #10. Lab declined the campaign while busy. Retry when Lab is free.")
        self.conn.execute("UPDATE dieter_chat_builds SET created_at=0, updated_at=0 WHERE id=?", (number,))
        self.db._commit()
        start = mock.Mock(return_value=False)
        for _ in range(3):
            self.b.idle_pick(1, [], None, [{"id": self.project, "name": "Test project"}], start)
            self.assertIn("waiting for Lab", " ".join(self.b.why_not))
        start.assert_not_called()
        self.assertEqual(self.b.pipeline_status(1)["waiting_projects"], [
            {"project_id": self.project, "build_id": number, "reason": "waiting for Lab to be free"}])
        self.assertEqual(self.b.pipeline_status(2)["waiting_projects"], [])
        self.conn.execute("UPDATE lab_runs SET state='completed' WHERE user_id=1")
        self.assertTrue(self.b.project_eligible(self.project))
        self.assertEqual(self.b.pipeline_status(1)["waiting_projects"], [])

    def test_paused_campaign_reserves_lab_even_between_runs(self):
        LabStore(self.db)._conn()
        self.conn.execute("INSERT INTO lab_campaigns(id,user_id,campaign_key,state,steps_json) "
                          "VALUES ('one',1,'test','paused','[]')")
        self.finish("Recorded a check.", project={"note": "Wait until Lab is free."})
        self.assertFalse(self.b.project_eligible(self.project))
        self.conn.execute("UPDATE lab_campaigns SET state='completed'")
        self.assertTrue(self.b.project_eligible(self.project))

    def test_new_note_or_edited_action_wakes_but_a_build_note_does_not(self):
        self.states["", 90] = "open"
        for pr in (10, 11):
            number = self.finish("Action #41 is done. Next step waits on #90.", pr)
            self.db.add_note(self.project, "Automated progress", source_build_id=number)
            self.assertFalse(self.b.project_eligible(self.project))
            if pr == 10:
                self.db.add_note(self.project, "Try something else.")
            else:
                self.conn.execute("UPDATE recommended_actions SET action='New work' WHERE project_id=?", (self.project,))
            self.assertTrue(self.b.project_eligible(self.project))

    def test_local_output_and_different_prerequisite_have_separate_checks(self):
        Repos(self.db).set_lives_in(self.project, "local:dieter-research")
        repo = builds.REPO.split("/")[0] + "/dieter-research"
        self.states[repo, 10] = "open"
        self.states["", 91] = None
        self.finish("PR #10 records the results.", project={"waiting_note": "After review and merge of PR #91, run."})
        self.assertIn("#91", self.b.project_wait_reason(self.project))
        self.states["", 91] = "merged"
        self.assertIn("#10", self.b.project_wait_reason(self.project))
        self.states[repo, 10] = "merged"
        self.assertTrue(self.b.project_eligible(self.project))

    def test_report_completion_releases_even_a_no_code_reply(self):
        report = self.conn.execute(
            "INSERT INTO app_feedback_reports(title,raw_feedback,user_id,status) VALUES ('test','test',1,'watching')"
        ).lastrowid
        self.finish(f"Nothing to build. Waiting for Studio report #{report}.", pr=None)
        self.assertIn(f"Studio report #{report}", self.b.project_wait_reason(self.project))
        self.conn.execute("UPDATE app_feedback_reports SET status='done' WHERE id=?", (report,))
        self.assertTrue(self.b.project_eligible(self.project))

    def test_no_wait_for_incidental_mentions(self):
        self.assertEqual(project_waits.dependencies("Lab finished. PR #10 merged. Check Studio #7 next."), "")
        self.finish("Ran the Lab check. Continue the next action.")
        self.assertTrue(self.b.project_eligible(self.project))
