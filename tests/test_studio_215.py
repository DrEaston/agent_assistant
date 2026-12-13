"""Studio #215: a build's lane and model are the runner that really took it."""

import tempfile
import time
import unittest
from pathlib import Path

from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.executive import store as executive
from database import Database, reset_current_user_id, set_current_user_id


class Studio215Tests(unittest.TestCase):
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

    def build(self, lane, model="claude", report=None):
        conn = self.builds._conn()
        now = time.time()
        cur = conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,"
                           "report_id,model,builder_lane) VALUES (1,1,'x','queued',?,?,?,?,?)",
                           (now, now, report, model, lane))
        self.db._commit()
        return cur.lastrowid

    def decision(self, build_id, executor="codex"):
        executive.log_decision(self.db, "report", 5, "report 5", [], "why", executor=executor, build_id=build_id)

    def executor(self, build_id):
        return executive._conn(self.db).execute(
            "SELECT executor FROM executive_decisions WHERE build_id=?", (build_id,)).fetchone()[0]

    def test_studio_215_codex_claim_of_a_claude_offer_fixes_the_lane(self):
        build_id = self.build("claude", model="codex")  # offered as Claude, Codex takes it
        self.decision(build_id, "claude")
        self.builds._reserve_codex_build(build_id, 1, "laptop/slot-1", {"model": "gpt-test", "dieter_repo": True})
        row = self.builds._row(build_id)
        self.assertEqual(row["model"], "codex")
        self.assertEqual((row["builder_lane"], row["runner_model"]), ("codex", "gpt-test"))
        self.assertEqual(self.executor(build_id), "codex")

    def test_studio_215_each_runner_is_recorded_as_itself(self):
        for lane, model, expect in (("claude", "", "not reported"), ("claude_duet", "opus-x", "opus-x"),
                                    ("codex", "gpt-y", "gpt-y")):
            build_id = self.build("codex" if lane != "codex" else "claude", model="claude")
            self.decision(build_id, "codex")
            self.builds.record_runner(build_id, lane, model)
            row = self.builds._row(build_id)
            self.assertEqual((row["builder_lane"], row["runner_model"]), (lane, expect))
            self.assertEqual(self.executor(build_id), lane)

    def test_studio_215_log_pick_names_the_build_lane_not_the_preference(self):
        for lane in ("claude", "claude_duet"):
            build_id = self.build(lane, report=77)
            self.builds._log_pick("report", 77, [], [], set(), "test")
            self.assertEqual(self.executor(build_id), lane)
            self.builds._conn().execute("DELETE FROM dieter_chat_builds WHERE id=?", (build_id,))

    def test_studio_215_plan_doc_lists_nine_steps(self):
        text = Path("docs/build_system_redesign_plan.md").read_text(encoding="utf-8")
        for n in range(1, 10):
            self.assertIn(f"\n{n}. **#", text)

    def test_studio_215_github_state_beats_notes(self):
        build_id = self.build("claude")
        self.builds._set(build_id, pull_request=111)  # a note guessed wrong
        pulls = [{"number": 222, "branch": f"chat-{build_id}-x", "state": "merged", "merge_sha": "abc123"}]
        self.assertEqual(1, self.builds.sync_github_pulls(1, pulls))
        row = self.builds.timeline(1)["builds"][0]
        self.assertEqual((222, "merged", "abc123"), (row["pull_request"], row["pull_request_state"], row["merge_commit"]))

    def test_studio_215_branch_finds_pull_request_without_notes(self):
        named, bare, other = self.build("claude"), self.build("codex", "codex"), self.build("claude")
        self.builds._set(named["id"] if isinstance(named, dict) else named, pull_request=50)
        pulls = [{"number": 50, "branch": "someone-else", "state": "closed", "merge_sha": ""},
                 {"number": 60, "branch": f"chat-{bare}-y", "state": "open", "merge_sha": ""}]
        self.assertEqual(2, self.builds.sync_github_pulls(1, pulls))
        states = {b["id"]: (b["pull_request"], b["pull_request_state"]) for b in self.builds.timeline(1)["builds"]}
        self.assertEqual((50, "closed"), states[named])
        self.assertEqual((60, "open"), states[bare])
        self.assertEqual((None, "not checked"), states[other])



if __name__ == "__main__":
    unittest.main()
