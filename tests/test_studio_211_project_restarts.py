"""Studio #211: Always on restarted projects every minute on work that was already done.

Dec 13, 07:40-07:49 UTC: projects 23 and 24 ran three or four times each, about a minute apart. Each run only said
the selected action was already completed, so it left no branch, no pull request and no recognised "nothing to
build" outcome, and nothing stopped the next start. The restart-loop health check (#118, #126) then fired.
"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import health_builds
from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio211ProjectRestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=lambda *a: None, pr_state=lambda w: "merged")
        self.project = self.db.add_project("A research project")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def run_once(self, reply="Researched the next action and added a note.", ago=0, **fields):
        self.b.start_idle_project(self.project, "A research project", "Research the next action", action_id=1)
        build = self.b._latest_for("project_id", self.project)["id"]
        self.b.update(build, reply=reply)
        if fields:
            self.b._set(build, **fields)
        if ago:
            self.b._conn().execute("UPDATE dieter_chat_builds SET created_at = ?, updated_at = ? WHERE id = ?",
                                   (time.time() - ago, time.time() - ago, build))
            self.db._commit()
        return build

    def test_studio_211_third_project_run_in_an_hour_without_work_waits(self):
        self.run_once()
        self.assertTrue(self.b.project_eligible(self.project))
        self.run_once()
        self.assertFalse(self.b.project_eligible(self.project))
        self.assertTrue(health_builds.restart_loop(self.db).ok)  # only two started: not a loop yet

    def test_studio_211_runs_with_a_pull_request_or_older_than_an_hour_do_not_count(self):
        self.run_once(pull_request=12)
        self.run_once(ago=3700)
        self.assertTrue(self.b.project_eligible(self.project))

    def test_studio_211_already_done_replies_are_nothing_to_build(self):
        for reply in (
                "Action #174 was already completed in the project's latest note, so I did not repeat the research "
                "or create a pull request.",
                "This action was already completed and recorded on project #23, so I did not repeat the model or "
                "change the repository."):
            self.assertEqual(chat_builds.empty_outcome(reply), "nothing_to_build", reply)
        self.assertEqual(chat_builds.empty_outcome("I built the first-pass model and added a note."), "")


if __name__ == "__main__":
    unittest.main()
