"""A Codex worker that lost its build can't carry on (Studio #180): disconnect, take-back, reassignment, reconnect."""

import importlib.util
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues.store import StudioStore
from core.chat import builds as builds_module
from core.chat import routes as chat_routes
from core.chat.builds import LEASE_LOST, Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


worker = load("codex_build_worker_180", "scripts/codex_build_worker.py")


def conflict(body=b'{"error": "lost", "lost": true}'):
    return urllib.error.HTTPError("https://askdieter.ai/x", 409, "Conflict", {}, io.BytesIO(body))


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "fence.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.sent = []
        self.branches = {}
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda work: "open",
                             find_branch=lambda build_id, repo=None: self.branches.get(build_id, ""))
        self.studio = StudioStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.db._commit()
        return cur.lastrowid

    def start(self):
        return self.builds.start(self.chats.create("Synthetic")["id"], "work", report_id=self.report())

    def work(self, worker, attempts=True, slots=None):
        caps = {"worker_id": worker, "dieter_repo": True}
        if attempts:
            caps["attempts"] = True
        if slots:
            caps["slots"] = slots
        return self.builds.codex_work(caps)

    def go_quiet(self, build_id):
        stale = time.time() - builds_module.STALE_SECONDS - 60
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?", (stale, build_id))
        self.db._commit()

    def two_slots(self):
        self.builds.set_setting(1, "codex_slots_per_machine", "2")
        now = time.time()
        UsageMonitor(self.db).record_snapshot(1, {
            "provider": "openai", "source_kind": "codex_session_log", "product": "shared_agent_pool",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Codex shared pool",
            "availability": "current", "observed_at": now, "remaining_percent": 90.0, "reset_at": now + 3 * 86400})




class FenceTests(_Setup):
    def test_studio_180_disconnect_reassign_reconnect_rejects_every_late_call(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        got = self.work("pc")
        self.assertEqual(got["build"], build["id"])
        attempt = got["attempt"]
        self.assertTrue(attempt)
        # The worker disconnects; ten minutes later its build is taken back, its branch kept.
        self.branches[build["id"]] = f"chat-{build['id']}-work"
        self.go_quiet(build["id"])
        self.assertEqual(self.builds.stop_unresponsive(1), [build["id"]])
        row = self.builds._row(build["id"])
        self.assertEqual((row["status"], row["outcome"]), ("stopped", LEASE_LOST))
        # Reassignment: the work starts again and another slot takes it.
        again = self.start()
        other = self.work("laptop")
        self.assertEqual(other["build"], again["id"])
        # The first worker reconnects: heartbeat, progress, reply and failure report are all refused.
        for call in ({"status": "working"}, {"status": "working", "progress": "still going"},
                     {"status": "done", "reply": "Finished", "pull_request": 7}):
            self.assertIsNotNone(self.builds.fence(build["id"], "pc", attempt))
            self.assertIsNone(self.builds.update(build["id"], worker_id="pc", attempt=attempt, **call))
        row = self.builds._row(build["id"])
        self.assertEqual((row["status"], row["outcome"]), ("stopped", LEASE_LOST))
        self.assertFalse(row.get("reply"))
        self.assertIsNotNone(self.builds.fence(again["id"], "pc", attempt))  # nor can it touch the new build
        # The new owner carries on normally.
        self.assertIsNone(self.builds.fence(again["id"], "laptop", other["attempt"]))
        self.assertIsNotNone(self.builds.update(again["id"], status="working", progress="on it",
                                                worker_id="laptop", attempt=other["attempt"]))

    def test_studio_180_only_the_current_attempt_owns_the_build(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        got = self.work("pc")
        self.assertEqual(self.builds.fence(build["id"], "pc", "an old attempt"), "This attempt no longer owns the build.")
        self.assertEqual(self.builds.fence(build["id"], "pc", ""), "This attempt no longer owns the build.")
        self.assertEqual(self.builds.fence(build["id"], "pc/slot-2", got["attempt"]), "Another Codex slot has this build.")
        self.assertIsNone(self.builds.update(build["id"], status="working", worker_id="pc", attempt="an old attempt"))
        self.go_quiet(build["id"])
        self.assertIsNotNone(self.builds.update(build["id"], status="working", worker_id="pc", attempt=got["attempt"]))
        self.assertGreater(float(self.builds._row(build["id"])["updated_at"]), time.time() - 60)  # kept fresh

    def test_studio_180_an_older_worker_without_attempts_works_until_taken_back(self):
        self.assertIsNone(self.work("pc", attempts=False)["build"])
        build = self.start()
        got = self.work("pc", attempts=False)
        self.assertEqual(got["build"], build["id"])
        self.assertNotIn("attempt", got)
        self.assertIsNotNone(self.builds.update(build["id"], status="working", worker_id="pc"))
        self.go_quiet(build["id"])
        self.assertEqual(self.builds.revoke_stale_codex(1), [build["id"]])
        self.assertIsNone(self.builds.update(build["id"], status="done", reply="late", worker_id="pc"))
        self.assertIn("taken back", self.builds.fence(build["id"], "pc", ""))

    def test_studio_180_a_heartbeat_racing_the_take_back_never_revives_the_build(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        got = self.work("pc")
        self.go_quiet(build["id"])
        results = []
        barrier = threading.Barrier(2, timeout=5)

        def beat():
            token = set_current_user_id(1)
            try:
                barrier.wait()
                results.append(self.builds.update(build["id"], status="working", worker_id="pc",
                                                  attempt=got["attempt"]))
            finally:
                reset_current_user_id(token)

        def revoke():
            barrier.wait()
            results.append(self.builds.revoke_stale_codex(1))

        threads = [threading.Thread(target=beat), threading.Thread(target=revoke)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        row = self.builds._row(build["id"])
        # Either the beat landed first (the build stays live and nothing was revoked) or the take-back did (the
        # build is stopped for good and the beat was refused): never a stopped build that was then revived.
        if row["status"] == "stopped":
            self.assertEqual(row["outcome"], LEASE_LOST)
            self.assertIn([build["id"]], results)
        else:
            self.assertIn([], results)

    def test_studio_180_the_http_checkin_keeps_the_slot_count_and_capacity_counts_live_slots(self):
        self.two_slots()
        self.assertIsNone(self.work("pc/slot-1", slots=2)["build"])
        machine = self.builds.codex_status(1)["machines"][0]
        self.assertEqual(machine["capacity"], 1)  # only one slot has checked in so far
        self.assertIsNone(self.work("pc/slot-2", slots=2)["build"])
        self.assertEqual(self.builds.codex_status(1)["machines"][0]["capacity"], 2)
        first, second = self.start(), self.start()
        self.assertEqual(self.work("pc/slot-1", slots=2)["build"], first["id"])
        self.assertEqual(self.work("pc/slot-2", slots=2)["build"], second["id"])

    def test_studio_180_a_lone_slot_number_never_implies_more_slots(self):
        self.two_slots()
        # A one-slot worker whose id says slot 2 (an old setting) is not a two-slot PC.
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc/slot-2", "dieter_repo": True}))
        self.assertEqual(self.builds.codex_status(1)["machines"][0]["capacity"], 1)

    def test_studio_180_simultaneous_checkins_never_raise(self):
        self.two_slots()
        errors, results = [], []

        def check(worker):
            token = set_current_user_id(1)
            try:
                for _ in range(5):
                    results.append(self.work(worker, slots=2)["build"])
            except Exception as exc:  # sqlite3.InterfaceError before the lock covered the whole check-in
                errors.append(exc)
            finally:
                reset_current_user_id(token)

        self.assertIsNone(self.work("pc/slot-1", slots=2)["build"])
        self.assertIsNone(self.work("pc/slot-2", slots=2)["build"])
        builds = [self.start()["id"] for _ in range(2)]
        threads = [threading.Thread(target=check, args=(w,)) for w in ("pc/slot-1", "pc/slot-2")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(errors, [])
        taken = [b for b in results if b]
        self.assertEqual(sorted(set(taken)), sorted(builds))
        self.assertEqual(len(taken), len(set(taken)))  # no build handed to two slots


class FenceRouteTests(_Setup):
    """The worker's HTTP calls answer 409 with "lost" once the attempt lost the build; the worker then stops."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(chat_routes._setup, {"db": self.db, "dispatch": self.sent.append,
                                                     "find_branch": lambda build_id, repo=None: ""})
        patch.start()
        self.addCleanup(patch.stop)
        app = FastAPI()
        app.include_router(chat_routes.router)
        self.client = TestClient(app)

    def headers(self, worker, attempt=""):
        return {"X-Dieter-Build": "secret", "X-Dieter-Worker": worker, "X-Dieter-Attempt": attempt}

    def test_studio_180_routes_refuse_a_lost_attempt_and_serve_the_owner(self):
        checkin = self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"},
                                   json={"worker_id": "pc", "dieter_repo": True, "attempts": True})
        self.assertIsNone(checkin.json()["build"])
        build = self.start()
        got = self.client.post("/chat/api/codex/checkin", headers={"X-Dieter-Build": "secret"},
                               json={"worker_id": "pc", "dieter_repo": True, "attempts": True}).json()
        self.assertEqual(got["build"], build["id"])
        mine, stale = self.headers("pc", got["attempt"]), self.headers("pc", "an old attempt")
        base = f"/chat/api/builds/{build['id']}"
        self.assertEqual(self.client.post(base, headers=mine, json={"status": "working"}).status_code, 200)
        for method, path, body in (("get", base, None), ("get", base + "/messages", None),
                                   ("post", base + "/claims", {"claims": ["core/x.py"]}),
                                   ("post", base, {"status": "working", "progress": "late"}),
                                   ("post", base, {"status": "done", "reply": "late", "pull_request": 3}),
                                   ("post", base + "/token-usage", {"provider": "openai"})):
            answer = getattr(self.client, method)(path, headers=stale, **({"json": body} if body else {}))
            self.assertEqual(answer.status_code, 409, path)
            self.assertTrue(answer.json()["lost"])
        self.assertEqual(self.builds._row(build["id"])["status"] in ("starting", "working"), True)
        self.go_quiet(build["id"])
        self.builds.revoke_stale_codex(1)
        late = self.client.post(base, headers=mine, json={"status": "working", "worker_id": "pc",
                                                          "attempt": got["attempt"]})
        self.assertEqual(late.status_code, 409)
        self.assertEqual(self.builds._row(build["id"])["status"], "stopped")


class Done:
    def __init__(self, code=0, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


class WorkerFenceTests(unittest.TestCase):
    """The PC worker sends its attempt everywhere and stops, sending nothing more, once Dieter refuses it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        for name, value in (("HOME", root), ("CLONE", root / "codex-clone"), ("LOG", root / "w.log")):
            p = mock.patch.object(worker, name, value)
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch.dict(os.environ, {"DIETER_CODEX": "codex", "DIETER_BUILD_TOKEN": "t"}),
                  mock.patch.object(worker.socket, "gethostname", return_value="Kitchen-PC")):
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, env_seen):
        def run(cmd, cwd, env=None, **kw):
            self.calls.append(cmd)
            if cmd[:3] == ["git", "worktree", "add"]:
                wt = Path(cmd[-2])
                (wt / "docs").mkdir(parents=True)
                (wt / "docs" / "build_prompt.md").write_text("intro\n\n---\n\nDo the build.\n")
            if cmd[0] == "codex":
                env_seen.update(env or {})
                (Path(cmd[cmd.index("-C") + 1]) / ".dieter-reply.json").write_text("{}")
            return Done()
        return run

    def test_studio_180_the_worker_says_it_supports_attempts_and_keeps_the_token(self):
        self.assertTrue(worker.capabilities()["attempts"])

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return b'{"build": 4, "attempt": "abc"}'
        with mock.patch.object(worker.urllib.request, "urlopen", lambda request, timeout: Response()):
            self.assertEqual(worker.checkin(), (4, "", "", "abc"))
        headers = worker.identity_headers("t", "kitchen-pc", "abc")
        self.assertEqual((headers["X-Dieter-Worker"], headers["X-Dieter-Attempt"]), ("kitchen-pc", "abc"))

    def test_studio_180_a_refused_or_stopped_heartbeat_marks_the_attempt_lost(self):
        for answer in (conflict(), {"status": "stopped"}):
            lost, stop = threading.Event(), threading.Event()

            def post(answer=answer):
                if isinstance(answer, Exception):
                    raise answer
                return answer
            worker.heartbeat(1, "t", stop, every=0, post=post, lost=lost)
            self.assertTrue(lost.is_set())

    def test_studio_180_a_network_blip_is_not_a_lost_build(self):
        lost, stop, calls = threading.Event(), threading.Event(), []

        def post():
            calls.append(1)
            if len(calls) > 3:
                stop.set()
            raise OSError("offline")
        worker.heartbeat(1, "t", stop, every=0, post=post, lost=lost)
        self.assertFalse(lost.is_set())

    def test_studio_180_a_lost_build_sends_no_reply_and_no_failure_report(self):
        def beat(number, token, stop, every=60, post=None, worker=None, attempt="", lost=None):
            lost.set()  # Dieter took the build back while the agent ran
        failures, env_seen = [], {}
        with mock.patch.object(worker, "heartbeat", beat), \
                mock.patch.object(worker, "report_failure", lambda *a, **kw: failures.append(a)):
            self.assertEqual(worker.build(5, self.runner(env_seen), "t", attempt="abc"), "lease-lost")
        self.assertFalse(any("reply" in cmd for cmd in self.calls))
        self.assertEqual(failures, [])
        self.assertEqual(env_seen.get("DIETER_ATTEMPT"), "abc")  # the agent's own Dieter calls carry it too
        self.assertTrue(env_seen.get("DIETER_WORKER_ID"))

    def test_studio_180_the_agent_is_stopped_when_its_attempt_is_lost(self):
        lost = threading.Event()
        lost.set()
        started = time.monotonic()
        out = worker.run_watched([worker.sys.executable, "-c", "import time; time.sleep(30)"], ROOT, lost=lost)
        self.assertLess(time.monotonic() - started, 15)
        self.assertNotEqual(out.returncode, 0)

    def test_studio_180_the_build_script_stops_when_dieter_says_the_build_is_lost(self):
        chat = load("dieter_chat_180", ".github/scripts/dieter_chat.py")
        sent = []

        def refuse(request, timeout):
            sent.append(dict(request.header_items()))
            raise conflict()
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t", "DIETER_WORKER_ID": "pc",
                                          "DIETER_ATTEMPT": "abc"}), \
                mock.patch.object(chat.urllib.request, "urlopen", refuse), \
                mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                chat.dieter("POST", {"status": "working"})
        self.assertEqual(stopped.exception.code, 3)
        self.assertEqual((sent[0]["X-dieter-worker"], sent[0]["X-dieter-attempt"]), ("pc", "abc"))
        other = conflict(b'{"blocked_by": []}')
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t"}), \
                mock.patch.object(chat.urllib.request, "urlopen", mock.Mock(side_effect=other)):
            with self.assertRaises(urllib.error.HTTPError) as raised:
                chat.dieter("POST", {"claims": []}, "/claims")
        self.assertEqual(json.loads(raised.exception.read()), {"blocked_by": []})

    def test_studio_180_the_installer_never_cuts_off_a_running_build_without_force(self):
        text = (ROOT / "scripts" / "install_codex_worker.ps1").read_text()
        self.assertIn("[switch]$Force", text)
        self.assertIn("if ($activeBuild -and -not $Force)", text)


if __name__ == "__main__":
    unittest.main()
