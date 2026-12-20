"""Studio #301: Studio Now and its timeline poll faster (no no-op writes, one executions query, background PR refresh)."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio301Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def build(self, status="queued"):
        now = time.time()
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,model,builder_lane) "
            "VALUES (1,1,'x',?,?,?,'claude','claude')", (status, now, now))
        self.db._commit()
        return cur.lastrowid

    def test_studio_301_unchanged_pull_requests_write_and_commit_nothing(self):
        first, second = self.build(), self.build("failed")
        pulls = [{"number": 10, "branch": f"chat-{first}-a", "state": "open", "merge_sha": ""},
                 {"number": 11, "branch": f"chat-{second}-b", "state": "merged", "merge_sha": "abc"}]
        self.assertGreaterEqual(self.builds.sync_github_pulls(1, pulls), 2)
        row = self.builds._row(second)
        self.assertEqual("completed_elsewhere", row["recovery_disposition"])
        with mock.patch.object(self.db, "_commit") as commit, \
                mock.patch.object(self.builds, "_close_ended_work", return_value=0):
            for _ in range(3):
                self.assertEqual(0, self.builds.sync_github_pulls(1, pulls))
            commit.assert_not_called()
        stamp = self.builds._conn().execute("SELECT github_checked_at FROM dieter_chat_builds WHERE id=?",
                                            (first,)).fetchone()[0]
        self.builds.sync_github_pulls(1, pulls)
        self.assertEqual(stamp, self.builds._conn().execute(
            "SELECT github_checked_at FROM dieter_chat_builds WHERE id=?", (first,)).fetchone()[0])

    def test_studio_301_a_changed_pull_request_is_still_written(self):
        build_id = self.build()
        pull = {"number": 10, "branch": f"chat-{build_id}-a", "state": "open", "merge_sha": ""}
        self.builds.sync_github_pulls(1, [pull])
        pull = dict(pull, state="merged", merge_sha="def")
        self.assertEqual(1, self.builds.sync_github_pulls(1, [pull]))
        row = self.builds._row(build_id)
        self.assertEqual(("merged", "def"), (row["github_pr_state"], row["github_merge_sha"]))

    def test_studio_301_timeline_loads_executions_in_one_query(self):
        ids = [self.build() for _ in range(4)]
        conn = self.builds._conn()
        for build_id in ids[:3]:
            conn.execute("INSERT INTO dieter_build_executions (build_id,worker_id,provider,started_at) "
                         "VALUES (?,?,?,?)", (build_id, "w", "claude", time.time() - 60))
        self.db._commit()
        seen = []
        self.builds._conn().set_trace_callback(seen.append)
        try:
            bars = self.builds.timeline(1)["builds"]
        finally:
            self.builds._conn().set_trace_callback(None)
        # The timeline's main query names the table in subselects; only the per-attempt query selects build_id.
        batched = [s for s in seen if "FROM dieter_build_executions" in s and "build_id IN" in s]
        per_build = [s for s in seen if "FROM dieter_build_executions" in s and "WHERE build_id=" in s]
        self.assertEqual(1, len(batched))
        self.assertEqual([], per_build)
        self.assertEqual(4, len(bars))

    def test_studio_301_expired_pull_request_cache_returns_at_once_and_refreshes_behind(self):
        release, started = threading.Event(), threading.Event()

        def slow_fetch(params, shape, what):
            started.set()
            release.wait(5)
            return [{"number": 2, "title": "new", "url": "", "draft": False, "branch": ""}]

        old = [{"number": 1, "title": "old", "url": "", "draft": False, "branch": ""}]
        saved = dict(chat_builds._PR_CACHE)
        chat_builds._PR_CACHE.update(at=1.0, items=old)
        try:
            with mock.patch.object(chat_builds, "_fetch_github_pulls", side_effect=slow_fetch):
                began = time.time()
                self.assertEqual(old, chat_builds.open_pull_requests(now=1000.0))
                self.assertLess(time.time() - began, 1.0)
                self.assertTrue(started.wait(2))
                # A second poll while the refresh runs doesn't start another GitHub call.
                self.assertEqual(old, chat_builds.open_pull_requests(now=1001.0))
                self.assertEqual(1, chat_builds._fetch_github_pulls.call_count)
                release.set()
                for _ in range(50):
                    if chat_builds._PR_CACHE["items"] != old:
                        break
                    time.sleep(0.05)
                self.assertEqual(2, chat_builds._PR_CACHE["items"][0]["number"])
        finally:
            release.set()
            chat_builds._PR_CACHE.update(at=saved["at"], items=saved["items"])

    def test_studio_301_failed_refresh_keeps_the_stale_list_and_cold_cache_fetches_here(self):
        old = [{"number": 7, "state": "open", "branch": "", "merge_sha": ""}]
        saved = dict(chat_builds._ALL_PR_CACHE)
        try:
            chat_builds._ALL_PR_CACHE.update(at=1.0, items=old)
            with mock.patch.object(chat_builds, "_fetch_github_pulls", return_value=None):
                self.assertEqual(old, chat_builds.all_pull_requests(now=1000.0))
                for _ in range(50):
                    if chat_builds._ALL_PR_CACHE["at"] > 1.0:
                        break
                    time.sleep(0.05)
                self.assertEqual(old, chat_builds._ALL_PR_CACHE["items"])
            chat_builds._ALL_PR_CACHE.update(at=0.0, items=[])
            fresh = [{"number": 8, "state": "merged", "branch": "", "merge_sha": "x"}]
            with mock.patch.object(chat_builds, "_fetch_github_pulls", return_value=fresh):
                self.assertEqual(fresh, chat_builds.all_pull_requests(now=2000.0))
        finally:
            chat_builds._ALL_PR_CACHE.update(at=saved["at"], items=saved["items"])


if __name__ == "__main__":
    unittest.main()
