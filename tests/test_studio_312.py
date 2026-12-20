"""Studio #312: unattended worker polling releases claims after a pull request ends."""

import tempfile
import time
import unittest
import os
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio312Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "claims.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        self.builds.codex_checkin({"worker_id": "pc/slot-1", "dieter_repo": True, "attempts": True})

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def _ended_holder(self, number=718, state="open"):
        holder = self.builds.start(self.builds.chats.create()["id"], "holder")["id"]
        self.builds._set(holder, status="working")
        self.assertTrue(self.builds.declare_claims(holder, ["tests/"])["ok"])
        now = time.time()
        work = self.builds._conn().execute(
            "INSERT INTO dieter_build_work (user_id,origin,origin_id,branch,pull_request,state,created_at,updated_at) "
            "VALUES (1,'chat',?, ?, ?, 'open', ?, ?)",
            (holder, f"chat-{holder}-holder", number, now, now)).lastrowid
        self.builds._conn().execute(
            "UPDATE dieter_chat_builds SET work_id=?,pull_request=?,status='replied' WHERE id=?",
            (work, number, holder))
        self.db._commit()
        return holder, work

    def _queued(self):
        queued = self.builds.start(self.builds.chats.create()["id"], "queued")["id"]
        self.assertEqual("codex", self.builds._row(queued)["model"])
        self.assertTrue(self.builds.claims.add(queued, ["tests/"]))
        return queued

    def _checkin(self):
        return self.builds.codex_checkin({"worker_id": "pc/slot-1", "dieter_repo": True, "attempts": True})

    def test_merged_pull_releases_blocker_and_same_checkin_admits_work(self):
        holder, work = self._ended_holder()
        queued = self._queued()
        pulls = [{"number": 718, "branch": f"chat-{holder}-holder", "state": "merged", "merge_sha": "abc"}]
        with mock.patch.object(chat_builds, "all_pull_requests", return_value=pulls) as refresh:
            self.assertEqual(queued, self._checkin())
        refresh.assert_called_once_with()
        self.assertEqual("merged", self.builds._conn().execute(
            "SELECT state FROM dieter_build_work WHERE id=?", (work,)).fetchone()["state"])
        self.assertNotIn(holder, self.builds._holders(1))

    def test_open_or_unknown_github_answer_preserves_claim(self):
        holder, _ = self._ended_holder()
        self._queued()
        open_pull = [{"number": 718, "branch": f"chat-{holder}-holder", "state": "open", "merge_sha": ""}]
        for answer in (open_pull, []):
            with self.subTest(answer=answer), mock.patch.object(chat_builds, "all_pull_requests", return_value=answer):
                self.assertIsNone(self._checkin())
                self.assertIn(holder, self.builds._holders(1))

    def test_unblocked_poll_skips_github_and_running_holder_stays_protected(self):
        queued = self._queued()
        self.builds.claims.release(queued)
        with mock.patch.object(chat_builds, "all_pull_requests") as refresh:
            self.assertEqual(queued, self._checkin())
        refresh.assert_not_called()
        self.builds._set(queued, status="replied", claimed_by_worker="", lease_token="", lease_until=0)

        active = self.builds.start(self.builds.chats.create()["id"], "active")["id"]
        self.builds._set(active, status="working", claimed_by_worker="other", updated_at=time.time())
        self.assertTrue(self.builds.declare_claims(active, ["core/chat/"])["ok"])
        waiting = self.builds.start(self.builds.chats.create()["id"], "waiting")["id"]
        self.builds._set(waiting, model="codex", builder_lane="codex")
        self.builds.claims.add(waiting, ["core/chat/"])
        with mock.patch.object(chat_builds, "all_pull_requests", return_value=[]):
            self.assertIsNone(self.builds.codex_checkin(
                {"worker_id": "other-pc/slot-1", "dieter_repo": True, "attempts": True}))
        self.assertIn(active, self.builds._holders(1))


if __name__ == "__main__":
    unittest.main()
