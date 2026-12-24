"""Studio #380: Antigravity pull requests keep visible builder attribution."""

import tempfile
import time
import unittest
from pathlib import Path

from core.chat.builds import Builds, pull_request_builder
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class AntigravityPullRequestAttributionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def build(self):
        now = time.time()
        row = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,model,builder_lane) "
            "VALUES (1,1,'synthetic','replied',?,?,'claude','claude')", (now, now))
        self.db._commit()
        return row.lastrowid

    def test_documented_branch_or_body_label_identifies_antigravity(self):
        self.assertEqual("antigravity", pull_request_builder("antigravity/fix-widget", ""))
        self.assertEqual("antigravity", pull_request_builder("fix-widget", "Summary\n\nBuilt by: Antigravity"))
        self.assertEqual("", pull_request_builder("fix-widget", "Antigravity was discussed here."))

    def test_github_sync_puts_labeled_pr_on_antigravity_timeline_lane(self):
        build_id = self.build()
        self.builds._set(build_id, pull_request=901)
        pulls = [{"number": 901, "branch": "antigravity/fix-widget", "state": "merged",
                  "merge_sha": "abc", "builder": "antigravity"}]

        self.assertEqual(1, self.builds.sync_github_pulls(1, pulls))
        row = self.builds.timeline(1)["builds"][0]
        self.assertEqual(("antigravity", "Antigravity"), (row["builder"], row["lane_name"]))


if __name__ == "__main__":
    unittest.main()
