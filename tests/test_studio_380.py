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

    def test_documented_branch_or_body_label_identifies_all_agents(self):
        self.assertEqual("antigravity", pull_request_builder("antigravity/fix-widget", ""))
        self.assertEqual("antigravity", pull_request_builder("fix-widget", "Summary\n\nBuilt by: Antigravity"))
        self.assertEqual("codex", pull_request_builder("codex/123-fix", ""))
        self.assertEqual("codex", pull_request_builder("fix-widget", "Summary\n\nBuilt by: Codex"))
        self.assertEqual("claude", pull_request_builder("claude/fix-widget", ""))
        self.assertEqual("claude", pull_request_builder("fix-widget", "Built by: Claude Code"))
        self.assertEqual("claude_duet", pull_request_builder("claude-duet/review-fix", ""))
        self.assertEqual("claude_duet", pull_request_builder("fix-widget", "Built by: Claude Duet"))
        self.assertEqual("", pull_request_builder("fix-widget", "Antigravity and Codex were discussed here."))

    def test_github_sync_puts_labeled_pr_on_antigravity_timeline_lane(self):
        build_id = self.build()
        self.builds._set(build_id, pull_request=901)
        pulls = [{"number": 901, "branch": "antigravity/fix-widget", "state": "merged",
                  "merge_sha": "abc", "builder": "antigravity"}]

        self.assertEqual(1, self.builds.sync_github_pulls(1, pulls))
        row = self.builds.timeline(1)["builds"][0]
        self.assertEqual(("antigravity", "Antigravity"), (row["builder"], row["lane_name"]))

    def test_standalone_agent_pr_appears_on_timeline_without_studio_build_row(self):
        now = time.time()
        pulls = [
            {
                "number": 905,
                "branch": "antigravity/standalone-fix",
                "title": "Standalone Antigravity PR",
                "url": "https://github.com/DrEaston/agent_assistant/pull/905",
                "state": "open",
                "merge_sha": "",
                "created_at": now - 120,
                "ended_at": 0,
                "builder": "antigravity",
            },
            {
                "number": 906,
                "branch": "codex/direct-fix",
                "title": "Standalone Codex PR",
                "url": "https://github.com/DrEaston/agent_assistant/pull/906",
                "state": "merged",
                "merge_sha": "def456",
                "created_at": now - 300,
                "ended_at": now - 60,
                "builder": "codex",
            },
            {
                "number": 907,
                "branch": "manual-branch",
                "title": "Unattributed human PR",
                "state": "merged",
                "merge_sha": "999",
                "created_at": now - 200,
                "ended_at": now - 100,
                "builder": "",
            },
        ]

        self.assertEqual(2, self.builds.sync_github_pulls(1, pulls))
        # Second sync with identical data is a no-op (zero extra writes).
        self.assertEqual(0, self.builds.sync_github_pulls(1, pulls))
        # Standalone PRs never pollute running() or dieter_chat_builds.
        self.assertEqual([], self.builds.running(1))

        tl = self.builds.timeline(1, now=now)
        by_pr = {b["pull_request"]: b for b in tl["builds"]}
        self.assertEqual({905, 906}, set(by_pr))
        self.assertEqual(("antigravity", "Antigravity", True, "running"),
                         (by_pr[905]["builder"], by_pr[905]["lane_name"], by_pr[905]["running"], by_pr[905]["outcome"]))
        self.assertEqual(("codex", "Codex (chat PR)", False, "shipped"),
                         (by_pr[906]["builder"], by_pr[906]["lane_name"], by_pr[906]["running"], by_pr[906]["outcome"]))
        self.assertTrue(any(m["pull_request"] == 906 and m["build_id"] == "pr-906" for m in tl["markers"]))

        # Transition open -> merged updates in place cleanly.
        pulls[0] = {**pulls[0], "state": "merged", "merge_sha": "abc123", "ended_at": now - 10}
        self.assertEqual(1, self.builds.sync_github_pulls(1, pulls))
        tl_after = self.builds.timeline(1, now=now)
        pr905 = next(b for b in tl_after["builds"] if b["pull_request"] == 905)
        self.assertEqual(("shipped", False, "abc123"), (pr905["outcome"], pr905["running"], pr905["merge_commit"]))
        self.assertTrue(any(m["pull_request"] == 905 and m["build_id"] == "pr-905" for m in tl_after["markers"]))


if __name__ == "__main__":
    unittest.main()
