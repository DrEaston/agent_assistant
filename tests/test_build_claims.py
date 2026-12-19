"""File claims keep two builds off the same files (docs/build_collision_plan.md, phase 1)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat import claims
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class RuleTests(unittest.TestCase):
    def test_bad_paths_rejected(self):
        for bad in ("", "/etc/passwd", "../x", "a/../b", "a\\b", ".git/config", "C:/x", "nonsense-resource"):
            with self.assertRaises(ValueError, msg=bad):
                claims.normalize(bad)
        with self.assertRaises(ValueError):
            claims.normalize_all([])

    def test_normalizes(self):
        self.assertEqual(claims.normalize("./core//chat/"), ("core/chat/", "directory"))
        self.assertEqual(claims.normalize("api.py"), ("api.py", "file"))
        self.assertEqual(claims.normalize("navigation"), ("navigation", "resource"))

    def test_overlap_symmetric(self):
        f, d, r = ("core/chat/builds.py", "file"), ("core/chat/", "directory"), ("build-scheduler", "resource")
        other = ("apps/x/a.py", "file")
        for a, b, expect in ((f, f, True), (f, d, True), (d, f, True), (d, ("core/", "directory"), True),
                             (f, other, False), (f, r, True), (r, d, True), (other, r, False),
                             (("core/chat_other.py", "file"), d, False)):
            self.assertEqual(claims.overlap(a, b), expect, (a, b))
            self.assertEqual(claims.overlap(b, a), expect, (b, a))

    def test_summary(self):
        self.assertEqual(claims.summary([("navigation", "resource"), ("a.py", "file"), ("b.py", "file")]),
                         "navigation + 2 files or folders")
        self.assertEqual(claims.summary([("a.py", "file")]), "a.py")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.cancelled, self.dispatched = [], []
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append,
                                         pr_state=lambda work: "open",
                                         cancel=lambda url, repo=None: self.cancelled.append(url),
                                         find_branch=lambda bid, repo=None: f"chat-{bid}-x")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def running_build(self, request="x"):
        build = self.builds.start(self.chats.create()["id"], request)
        self.builds.update(build["id"], status="working", run_url=f"https://github.com/o/r/actions/runs/{build['id']}")
        return build["id"]

    def test_studio_111_overlapping_build_pauses_and_resumes(self):
        a, b = self.running_build(), self.running_build()
        self.assertTrue(self.builds.declare_claims(a, ["navigation", "docs/a.md"])["ok"])
        result = self.builds.declare_claims(b, ["templates/base.html"])  # inside navigation
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"][0]["build"], a)
        self.assertEqual(self.builds._row(b)["status"], "queued")
        self.assertEqual(len(self.cancelled), 1)
        self.assertIn("Waiting for build", self.builds.waiting_for(b))
        self.builds.drain(1)
        self.assertEqual(self.builds._row(b)["status"], "queued")  # still held
        self.builds.update(a, status="replied", reply="done")  # no pull request: claims let go
        self.builds.drain(1)
        self.assertEqual(self.builds._row(b)["status"], "starting")
        self.assertEqual(self.builds.waiting_for(b), "")

    def test_unrelated_builds_run_together(self):
        a, b = self.running_build(), self.running_build()
        self.builds.declare_claims(a, ["apps/kitchen/"])
        self.assertTrue(self.builds.declare_claims(b, ["apps/trainer/"])["ok"])
        self.assertEqual(self.builds._row(b)["status"], "working")

    def test_claims_only_widen_and_bad_claim_rejected(self):
        a = self.running_build()
        self.builds.declare_claims(a, ["a.py"])
        self.builds.declare_claims(a, ["b.py"])
        self.assertEqual([c for c, _ in self.builds.claims.claims(a)], ["a.py", "b.py"])
        bad = self.builds.declare_claims(a, ["../x"])
        self.assertFalse(bad["ok"])
        self.assertEqual([e["kind"] for e in self.builds.claims.events(a)], ["claim", "widen"])

    def test_widening_into_newer_build_pauses_the_newer(self):
        a, b = self.running_build(), self.running_build()
        self.builds.declare_claims(b, ["core/notify/"])
        self.assertTrue(self.builds.declare_claims(a, ["core/notify/push.py"])["ok"])
        self.assertEqual(self.builds._row(b)["status"], "queued")
        self.assertEqual(self.builds._row(a)["status"], "working")

    def test_open_pull_request_keeps_the_claim(self):
        a, b = self.running_build(), self.running_build()
        self.builds.declare_claims(a, ["api.py"])
        self.builds.update(a, status="replied", reply="done", pull_request=5, branch="chat-1-x")
        self.assertFalse(self.builds.declare_claims(b, ["api.py"])["ok"])

    def test_studio_224_continuation_does_not_deadlock_on_its_own_works_claim(self):
        first, continuation = self.running_build(), self.running_build()
        now = time.time()
        work = self.builds._conn().execute(
            "INSERT INTO dieter_build_work (user_id,origin,origin_id,branch,pull_request,state,created_at,updated_at) "
            "VALUES (1,'report',224,'chat-1-x',547,'open',?,?)", (now, now)).lastrowid
        self.builds._conn().execute("UPDATE dieter_chat_builds SET work_id=? WHERE id IN (?,?)",
                                    (work, first, continuation))
        self.builds.declare_claims(first, ["core/chat/builds.py"])
        self.builds.update(first, status="replied", reply="continue pull request 547")
        result = self.builds.declare_claims(continuation, ["core/chat/builds.py"])
        self.assertTrue(result["ok"])
        self.assertEqual(self.builds._row(continuation)["status"], "working")

    def test_dispatch_checks_area_fallback_claims(self):
        a = self.running_build()
        self.builds.declare_claims(a, ["apps/trainer/"])
        self.assertTrue(self.builds._must_wait(1, 999, "Trainer"))
        self.assertFalse(self.builds._must_wait(1, 999, "Kitchen / Recipes"))

    def test_studio_195_build_system_runs_beside_assistant_but_not_beside_itself(self):
        a = self.running_build()
        self.builds.declare_claims(a, ["core/chat/builds.py"])
        self.assertTrue(self.builds._must_wait(1, 999, "Build system"))
        self.assertFalse(self.builds._must_wait(1, 999, "Assistant / Planner"))

    def test_now_shows_claims(self):
        a = self.running_build()
        self.builds.declare_claims(a, ["navigation"])
        self.assertEqual(self.builds.running(1)[0]["claims"], "navigation")


if __name__ == "__main__":
    unittest.main()
