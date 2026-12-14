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


BANNER = ("OpenAI Codex v0.50\n--------\nworkdir: /w\nmodel: gpt-observed\nprovider: openai\n--------\n"
          "thinking\nmodel: gpt-agent-wrote-this\n")


class Ran:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


class Studio215ModelTests(unittest.TestCase):
    """Reopened Dec 13: every build said "not reported". Review 9 (Dec 14): only what the runner observed counts as
    the model; a configured model is marked as such; the AI's reply file never decides it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        env = mock.patch.dict(os.environ, {"DIETER_RUNNER_MODEL": "", "DIETER_RUNNER_MODEL_CONFIGURED": "",
                                           "CLAUDE_EXECUTION_FILE": "", "CLAUDE_MODEL": "",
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
            self.assertEqual(dieter_chat.runner_model(), "claude-test-model")

    def test_studio_215_observed_beats_configured_and_the_reply_never_counts(self):
        run_file = self.write("run.json", json.dumps([{"type": "system", "model": "claude-observed"}]))
        everything = {"CLAUDE_EXECUTION_FILE": run_file, "DIETER_RUNNER_MODEL": "gpt-observed",
                      "DIETER_RUNNER_MODEL_CONFIGURED": "gpt-configured", "CLAUDE_MODEL": "claude-configured"}
        with mock.patch.dict(os.environ, everything):
            self.assertEqual(dieter_chat.runner_model({"runner_model": "reply-says-this"}), "claude-observed")
        with mock.patch.dict(os.environ, dict(everything, CLAUDE_EXECUTION_FILE="")):
            self.assertEqual(dieter_chat.runner_model({"runner_model": "reply-says-this"}), "gpt-observed")
        with mock.patch.dict(os.environ, {"DIETER_RUNNER_MODEL_CONFIGURED": "gpt-configured"}):
            self.assertEqual(dieter_chat.runner_model({"runner_model": "reply-says-this"}), "gpt-configured (configured)")
        # Nothing observed or configured: unknown, whatever the AI wrote in its reply file.
        self.assertEqual(dieter_chat.runner_model({"runner_model": "reply-says-this"}), "")

    def test_studio_215_codex_header_is_observed_config_is_only_configured(self):
        self.assertEqual(codex_worker.observed_model(BANNER), "gpt-observed")
        self.assertEqual(codex_worker.observed_model("no header\nmodel: gpt-agent-wrote-this\n" + "x\n" * 40), "")
        self.assertEqual(codex_worker.observed_model("--------\nworkdir: /w\n--------\nmodel: gpt-late\n"), "")
        self.write("config.toml", 'model = "gpt-config"\n\n[profiles.fast]\nmodel = "gpt-mini"\n')
        with mock.patch.dict(os.environ, {"DIETER_CODEX_MODEL": "pinned-but-ignored"}):
            self.assertEqual(codex_worker.configured_model(), "gpt-config")
            self.assertEqual(codex_worker.runner_model_env("gpt-observed"),
                             {"DIETER_RUNNER_MODEL": "gpt-observed", "DIETER_RUNNER_MODEL_CONFIGURED": "gpt-config"})
            self.assertEqual(codex_worker.runner_model_env(""), {"DIETER_RUNNER_MODEL_CONFIGURED": "gpt-config"})
            self.assertEqual(codex_worker.failure_model("gpt-observed"), "gpt-observed")
            self.assertEqual(codex_worker.failure_model(""), "gpt-config (configured)")
        self.write("config.toml", '[profiles.fast]\nmodel = "gpt-mini"\n')
        self.assertEqual(codex_worker.configured_model(), "")
        self.assertEqual(codex_worker.failure_model(""), "")

    def test_studio_215_interactive_session_reports_the_model_app_server_runs(self):
        events = iter([
            {"id": 1, "result": {}}, {"id": 2, "result": {"account": {"type": "chatgpt"}}},
            {"id": 3, "result": {"thread": {"id": "t-1"}, "model": "gpt-app-server"}},
            {"id": 4, "result": {"turn": {"id": "u-1"}}},
            {"method": "item/agentMessage/delta", "params": {"threadId": "other", "model": "not-this-thread"}},
            {"method": "turn/completed", "params": {"threadId": "t-1", "turn": {"id": "u-1", "status": "failed"}}},
        ])
        observed = {}
        outcome = codex_worker.interactive_turn([].append, lambda _: next(events), lambda: {}, lambda line: None,
                                                codex_worker.HOME, "Build", codex_worker.time.monotonic() + 30,
                                                None, observed)
        self.assertEqual((outcome, observed.get("model")), ("failed", "gpt-app-server"))

    def test_studio_215_failed_build_keeps_its_model(self):
        bodies = []
        codex_worker.report_failure(3, "crash", "t", lambda req, timeout: bodies.append(json.loads(req.data)),
                                    runner_model="gpt-observed")
        codex_worker.report_failure(4, "crash", "t", lambda req, timeout: bodies.append(json.loads(req.data)))
        self.assertEqual(bodies[0]["runner_model"], "gpt-observed")
        self.assertNotIn("runner_model", bodies[1])


class Studio215WorkerEndToEndTests(unittest.TestCase):
    """The worker runs Codex (faked), finishes, and Dieter's route records the model Codex's header named."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        for name, value in (("HOME", root), ("CLONE", root / "clone"), ("LOG", root / "w.log")):
            patch = mock.patch.object(codex_worker, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (root / "clone" / ".git").mkdir(parents=True)
        (root / "codex-home").mkdir()
        (root / "codex-home" / "config.toml").write_text('model = "gpt-configured"\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {"DIETER_CODEX": "codex", "DIETER_BUILD_TOKEN": "secret",
                                           "DIETER_GITHUB_TOKEN": "gh", "CODEX_HOME": str(root / "codex-home"),
                                           "DIETER_CODEX_INTERACTIVE": "", "DIETER_RUNNER_MODEL": "",
                                           "DIETER_RUNNER_MODEL_CONFIGURED": "", "CLAUDE_EXECUTION_FILE": "",
                                           "CLAUDE_MODEL": ""})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def runner(self, header, reply_text, seen):
        def run(cmd, cwd, env=None, **kw):
            if cmd[:3] == ["git", "worktree", "add"]:
                tree = Path(cmd[-2])
                (tree / "docs").mkdir(parents=True)
                (tree / "docs" / "build_prompt.md").write_text("intro\n\n---\n\nDo the build.\n")
            if cmd[0] == "codex":
                if reply_text is not None:
                    (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text(reply_text)
                return Ran(out="final message\nmodel: gpt-agent-wrote-this\n", err=header)
            if len(cmd) > 2 and cmd[-1] == "reply":
                seen.update({k: v for k, v in (env or {}).items() if k.startswith("DIETER_RUNNER_MODEL")})
            return Ran()
        return run

    def test_studio_215_worker_completion_records_the_observed_model(self):
        seen = {}
        reply = json.dumps({"reply": "Done", "runner_model": "reply-claims-gpt-9"})
        self.assertEqual(codex_worker.build(7, self.runner(BANNER, reply, seen), "secret"), "replied")
        self.assertEqual(seen, {"DIETER_RUNNER_MODEL": "gpt-observed",
                                "DIETER_RUNNER_MODEL_CONFIGURED": "gpt-configured"})
        with mock.patch.dict(os.environ, seen):
            self.assertEqual(dieter_chat.runner_model(json.loads(reply)), "gpt-observed")

    def test_studio_215_worker_without_a_header_sends_only_the_configured_model(self):
        seen = {}
        self.assertEqual(codex_worker.build(8, self.runner("", "{}", seen), "secret"), "replied")
        self.assertEqual(seen, {"DIETER_RUNNER_MODEL_CONFIGURED": "gpt-configured"})
        with mock.patch.dict(os.environ, seen):
            self.assertEqual(dieter_chat.runner_model(), "gpt-configured (configured)")

    def test_studio_215_worker_failure_sends_the_observed_model(self):
        sent = []
        with mock.patch.object(codex_worker, "report_failure",
                               lambda n, tail, token, **kw: sent.append(kw.get("runner_model"))):
            self.assertEqual(codex_worker.build(9, self.runner(BANNER, None, {}), "secret"), "failed")
        self.assertEqual(sent, ["gpt-observed"])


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

    def codex_build(self):
        checkin = {"worker_id": "pc", "dieter_repo": True, "attempts": True}
        self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"}, json=checkin)
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.db._commit()
        build = self.builds.start(self.chats.create("Synthetic")["id"], "work", report_id=cur.lastrowid)
        got = self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"}, json=checkin).json()
        self.assertEqual(got["build"], build["id"])
        return build["id"], {"X-Dieter-Build": "secret", "X-Dieter-Worker": "pc", "X-Dieter-Attempt": got["attempt"]}

    def test_studio_215_failed_codex_build_records_its_model(self):
        build_id, headers = self.codex_build()
        failed = self.client.post(f"/chat/api/builds/{build_id}", headers=headers,
                                  json={"status": "failed", "reply": "Codex didn't finish this one.",
                                        "runner_model": "gpt-observed"})
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(self.builds._row(build_id)["runner_model"], "gpt-observed")

    def test_studio_215_configured_model_never_replaces_an_observed_one(self):
        build_id, _ = self.codex_build()
        self.builds.record_runner(build_id, "codex", "gpt-observed")
        self.builds.record_runner(build_id, "codex", "gpt-configured (configured)")
        self.assertEqual(self.builds._row(build_id)["runner_model"], "gpt-observed")
        self.builds.record_runner(build_id, "codex", "gpt-newer-observed")
        self.assertEqual(self.builds._row(build_id)["runner_model"], "gpt-newer-observed")
