"""Studio #215: a build's lane and model are the runner that really took it."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.chat import routes as chat_routes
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


ROOT = Path(__file__).parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dieter_chat = _load("dieter_chat_215", ".github/scripts/dieter_chat.py")
codex_worker = _load("codex_build_worker_215", "scripts/codex_build_worker.py")


class Studio215ModelTests(unittest.TestCase):
    """Reopened Dec 13: every build said "not reported". Each runner now sends the model that ran with its reply."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        env = mock.patch.dict(os.environ, {"DIETER_RUNNER_MODEL": "", "CLAUDE_EXECUTION_FILE": "", "CLAUDE_MODEL": "",
                                           "DIETER_CODEX_MODEL": "", "CODEX_HOME": self.tmp.name,
                                           "DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text):
        path = Path(self.tmp.name) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_studio_215_claude_code_run_reports_the_model_from_its_execution_file(self):
        init = {"type": "system", "subtype": "init", "model": "claude-test-model"}
        as_list = self.write("run.json", json.dumps([init, {"type": "assistant"}]))
        as_lines = self.write("run.jsonl", json.dumps({"type": "user"}) + "\n" + json.dumps(init) + "\n")
        self.assertEqual(dieter_chat.model_from_execution_file(as_list), "claude-test-model")
        self.assertEqual(dieter_chat.model_from_execution_file(as_lines), "claude-test-model")
        self.assertEqual(dieter_chat.model_from_execution_file(self.write("none.json", "[]")), "")
        self.assertEqual(dieter_chat.model_from_execution_file(str(Path(self.tmp.name) / "missing.json")), "")
        with mock.patch.dict(os.environ, {"CLAUDE_EXECUTION_FILE": as_list}):
            self.assertEqual(dieter_chat.runner_model({}), "claude-test-model")

    def test_studio_215_runner_model_order(self):
        self.assertEqual(dieter_chat.runner_model({}), "")
        with mock.patch.dict(os.environ, {"CLAUDE_MODEL": "from-env"}):
            self.assertEqual(dieter_chat.runner_model({}), "from-env")
            with mock.patch.dict(os.environ, {"DIETER_RUNNER_MODEL": "gpt-worker"}):
                self.assertEqual(dieter_chat.runner_model({}), "gpt-worker")
                self.assertEqual(dieter_chat.runner_model({"runner_model": "said  by\nreply"}), "said by reply")

    def test_studio_215_codex_worker_reads_its_model(self):
        banner = "OpenAI Codex v0.50\n--------\nworkdir: /w\nmodel: gpt-5-codex\nprovider: openai\n--------\n"
        self.assertEqual(codex_worker.codex_model(banner), "gpt-5-codex")
        self.write("config.toml", 'model = "gpt-config"\n\n[profiles.fast]\nmodel = "gpt-mini"\n')
        self.assertEqual(codex_worker.codex_model("no banner here"), "gpt-config")
        self.write("config.toml", '[profiles.fast]\nmodel = "gpt-mini"\n')
        self.assertEqual(codex_worker.codex_model(""), "")
        with mock.patch.dict(os.environ, {"DIETER_CODEX_MODEL": "pinned"}):
            self.assertEqual(codex_worker.codex_model(banner), "pinned")


class Studio215FinishRouteTests(unittest.TestCase):
    """A Codex build learns its model only when it finishes, so the finish call must record it (it skipped Codex)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "route.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None, pr_state=lambda work: "open",
                             find_branch=lambda build_id, repo=None: "")
        patch = mock.patch.dict(chat_routes._setup, {"db": self.db, "dispatch": lambda *_: None,
                                                     "find_branch": lambda build_id, repo=None: ""})
        patch.start()
        self.addCleanup(patch.stop)
        app = FastAPI()
        app.include_router(chat_routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_215_codex_finish_records_the_model_that_ran(self):
        checkin = {"worker_id": "pc", "dieter_repo": True, "attempts": True}
        self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"}, json=checkin)
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.db._commit()
        build = self.builds.start(self.chats.create("Synthetic")["id"], "work", report_id=cur.lastrowid)
        got = self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"},
                               json=checkin).json()
        self.assertEqual(got["build"], build["id"])
        self.assertEqual(self.builds._row(build["id"])["runner_model"], "not reported")
        headers = {"X-Dieter-Build": "secret", "X-Dieter-Worker": "pc", "X-Dieter-Attempt": got["attempt"]}
        done = self.client.post(f"/chat/api/builds/{build['id']}", headers=headers,
                                json={"status": "replied", "reply": "Done", "runner_model": "gpt-5-codex"})
        self.assertEqual(done.status_code, 200)
        row = self.builds._row(build["id"])
        self.assertEqual((row["builder_lane"], row["runner_model"]), ("codex", "gpt-5-codex"))
