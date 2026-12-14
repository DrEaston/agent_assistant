"""Work whose pull request merged or closed lets go of its file claims (coord #59; blocked #224's build 641).

Before this, a work row stayed 'open' until a new build was queued from the same origin, so an ended build kept
holding its claims after GitHub had merged its pull request, and unrelated builds waited behind it."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import routes as issues_routes
from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class StaleWorkClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=lambda *a: None,
                                         pr_state=lambda work: "open", cancel=lambda url, repo=None: None,
                                         find_branch=lambda bid, repo=None: f"chat-{bid}-x")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def ended_build_with_work(self, number, recorded_state=None, claim="core/chat/"):
        """A build that ended with a pull request, its work still 'open', holding a claim (core/chat/ by default)."""
        build = self.builds.start(self.chats.create()["id"], "x")["id"]
        self.builds.update(build, status="working", run_url=f"https://github.com/o/r/actions/runs/{build}")
        self.assertTrue(self.builds.declare_claims(build, [claim])["ok"])
        conn = self.builds._conn()
        now = time.time()
        work = conn.execute("INSERT INTO dieter_build_work (user_id, origin, origin_id, branch, pull_request, state, "
                            "created_at, updated_at) VALUES (1, 'chat', ?, ?, ?, 'open', ?, ?)",
                            (build, f"chat-{build}-x", number, now, now)).lastrowid
        conn.execute("UPDATE dieter_chat_builds SET work_id = ?, pull_request = ?, github_pr = ?, "
                     "github_pr_state = ? WHERE id = ?",
                     (work, number, number if recorded_state else None, recorded_state, build))
        self.builds.update(build, status="replied", reply="opened a pull request")
        return build, work

    def work_state(self, work):
        return self.builds._conn().execute("SELECT state, updated_at FROM dieter_build_work WHERE id = ?",
                                           (work,)).fetchone()

    def test_merged_pull_request_closes_work_and_releases_claims(self):
        build, work = self.ended_build_with_work(525)
        self.assertIn(build, self.builds._holders(1))  # the stale hold that blocked build 641
        before = self.work_state(work)["updated_at"]
        pulls = [{"number": 525, "branch": f"chat-{build}-x", "state": "merged", "merge_sha": "abc"}]
        self.builds.sync_github_pulls(1, pulls)
        row = self.work_state(work)
        self.assertEqual(row["state"], "merged")
        self.assertEqual(row["updated_at"], before)  # timeline markers keep their times
        self.assertNotIn(build, self.builds._holders(1))

    def test_empty_sync_backfills_from_recorded_state_only(self):
        merged_build, merged_work = self.ended_build_with_work(533, recorded_state="merged")
        open_build, open_work = self.ended_build_with_work(540, recorded_state="open", claim="apps/kitchen/")
        self.assertEqual(1, self.builds.sync_github_pulls(1, []))
        self.assertEqual(self.work_state(merged_work)["state"], "merged")
        self.assertEqual(self.work_state(open_work)["state"], "open")
        holders = self.builds._holders(1)
        self.assertNotIn(merged_build, holders)
        self.assertIn(open_build, holders)

    def test_closed_pull_request_closes_work(self):
        build, work = self.ended_build_with_work(600)
        self.builds.sync_github_pulls(1, [{"number": 600, "branch": "someone-else", "state": "closed",
                                           "merge_sha": ""}])
        self.assertEqual(self.work_state(work)["state"], "closed")
        self.assertNotIn(build, self.builds._holders(1))

    def test_open_pull_request_keeps_holding(self):
        build, work = self.ended_build_with_work(601)
        self.builds.sync_github_pulls(1, [{"number": 601, "branch": f"chat-{build}-x", "state": "open",
                                           "merge_sha": ""}])
        self.assertEqual(self.work_state(work)["state"], "open")
        self.assertIn(build, self.builds._holders(1))


    def test_reopened_pull_request_keeps_holding_despite_closed_history(self):
        # review 11 on #537: a build recorded "closed", then the pull request was reopened; GitHub says open now.
        build, work = self.ended_build_with_work(602, recorded_state="closed")
        # older than sync's seven-day window, so its recorded "closed" isn't refreshed
        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at = ? WHERE id = ?",
                                    (time.time() - 30 * 86400, build))
        self.builds.sync_github_pulls(1, [{"number": 602, "branch": "someone-else", "state": "open",
                                           "merge_sha": ""}])
        self.assertEqual(self.work_state(work)["state"], "open")
        self.assertIn(build, self.builds._holders(1))

    def test_unlisted_pull_request_closed_in_history_keeps_holding(self):
        # Outside GitHub's list (or GitHub couldn't answer), a recorded "closed" may since have been reopened.
        build, work = self.ended_build_with_work(603, recorded_state="closed")
        self.builds.sync_github_pulls(1, [{"number": 999, "branch": "other", "state": "open", "merge_sha": ""}])
        self.builds.sync_github_pulls(1, [])
        self.assertEqual(self.work_state(work)["state"], "open")
        self.assertIn(build, self.builds._holders(1))

    def test_unlisted_pull_request_merged_in_history_closes(self):
        build, work = self.ended_build_with_work(604, recorded_state="merged")
        self.builds.sync_github_pulls(1, [{"number": 999, "branch": "other", "state": "open", "merge_sha": ""}])
        self.assertEqual(self.work_state(work)["state"], "merged")
        self.assertNotIn(build, self.builds._holders(1))

    def test_listed_state_beats_history(self):
        # GitHub's current answer wins over an older build record in either direction.
        build, work = self.ended_build_with_work(605, recorded_state="merged")
        self.builds.sync_github_pulls(1, [{"number": 605, "branch": "someone-else", "state": "open",
                                           "merge_sha": ""}])
        self.assertEqual(self.work_state(work)["state"], "open")

    def test_studio_224_hourly_tick_syncs_ended_pull_requests_without_opening_now(self):
        pulls = [{"number": 547, "branch": "chat-1-x", "state": "closed", "merge_sha": ""}]
        sync = mock.Mock()
        fake_builds = mock.Mock(sync_github_pulls=sync)
        state = {"store": None, "reviews": None, "db": self.db, "require_admin": None,
                 "summarize": None, "areas": ()}
        with mock.patch.object(issues_routes, "_state", state), \
             mock.patch("apps.issues.health.run_due_checks"), \
             mock.patch("apps.issues.audit.run"), \
             mock.patch("core.chat.routes.builds", return_value=fake_builds), \
             mock.patch("core.chat.builds.all_pull_requests", return_value=pulls), \
             mock.patch("core.notify.push.available", return_value=False):
            issues_routes.tick(1)
        sync.assert_called_once_with(1, pulls)


if __name__ == "__main__":
    unittest.main()
