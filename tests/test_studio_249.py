"""The laptop worker's claims reach Dieter again after the shared runner path (Studio #249). The #218 rollout moved
the worker's check-in to /chat/api/runners/codex/claim, but sign-in still guarded that path: without a session the
request was sent to /login, the worker read the sign-in page as its answer and every claim failed to parse. The
runner routes check DIETER_BUILD_TOKEN themselves, like /chat/api/codex/, and the updater's probe now asks on the same
path, so a worker whose claims can't get past sign-in is never installed. Made-up data only."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.notify import routes as notify_routes
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("codex_build_worker_249", ROOT / "scripts" / "codex_build_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)

RUNNER_PATHS = ("/chat/api/runners/codex/claim", "/chat/api/runners/codex/probe", "/chat/api/runners/codex/finish/1")


class _Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.value).encode()


class Studio249SignInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def test_studio_249_runner_paths_reach_their_token_check_without_a_session(self):
        client = TestClient(self.api.app)
        client.cookies.clear()
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "worker-secret"}):
            for path in RUNNER_PATHS:
                got = client.post(path, json={}, headers={"X-Dieter-Build": "nope"}, follow_redirects=False)
                self.assertEqual(401, got.status_code, path)  # the route's own token check, not a redirect to /login
                self.assertEqual({"error": "Not allowed."}, got.json(), path)

    def test_studio_249_every_runner_route_is_public_to_sign_in(self):
        runner_routes = [r.path for r in chat_routes.router.routes if r.path.startswith("/chat/api/runners/")]
        self.assertGreaterEqual(len(runner_routes), 3)
        source = (ROOT / "api.py").read_text(encoding="utf-8")
        self.assertIn('"/chat/api/runners/",', source)


class Studio249ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "probe.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *a: None, pr_state=lambda work: "open")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_antigravity_idle_is_authenticated_expires_and_cannot_claim(self):
        self.builds.set_setting(1, "antigravity_seen", time.time())
        with mock.patch.object(chat_routes, "builds", return_value=self.builds), \
                mock.patch.object(self.builds, "runner_claim", return_value=None) as claim, \
                mock.patch.object(self.builds, "drain") as drain:
            beat = chat_routes.antigravity_heartbeat
            body = {"reason": "quota-low"}
            self.assertEqual(401, beat(body, "wrong").status_code)
            self.assertEqual(422, beat({"reason": "raw output"}, "secret").status_code)
            self.assertTrue(self.builds.antigravity_alive(1))
            self.assertEqual({"ok": True}, beat(body, "secret"))
            self.assertFalse(self.builds.antigravity_alive(1))
            status = self.builds.pipeline_status(1)["antigravity_idle"]
            self.assertEqual(status["reason"], "quota-low")
            with mock.patch("time.time", return_value=status["seen_at"] + 3600):
                self.assertIsNone(self.builds.antigravity_idle_status(1))
            claim.assert_not_called()
            drain.assert_not_called()
            self.builds.runner_work("antigravity", {})
            self.assertTrue(self.builds.antigravity_alive(1))
            self.assertIsNone(self.builds.antigravity_idle_status(1))

    def test_antigravity_sign_in_only_alerts_the_owner_once_until_verified_recovery(self):
        conn = self.db.connect()
        conn.executemany("INSERT INTO users(id,email,password_hash,role) VALUES(?,?,?,?)",
                         [(12, "owner@example.invalid", "-", "admin"), (13, "other@example.invalid", "-", "user")])
        self.db._commit()
        notices = NotifyStore(self.db)
        notices.after_post = mock.Mock()
        beat = chat_routes.antigravity_heartbeat
        caps = {"worker_id": "test/antigravity-1", "model": "gemini-test (configured)"}
        with mock.patch.object(chat_routes, "builds", return_value=self.builds), \
                mock.patch.object(notify_routes, "store", return_value=notices):
            self.assertEqual(401, beat({"reason": "sign-in-required"}, "wrong").status_code)
            for reason in ("sign-in-unverified", "cli-missing", "quota-low", "usage-unavailable"):
                beat({"reason": reason}, "secret")
            notices.after_post.assert_not_called()
            missing = {"reason": "sign-in-required", "user_id": 13, "url": "https://invalid.example"}
            beat(missing, "secret")
            first, = notices.posted(12)
            self.assertEqual(notices.posted(13), [])
            self.assertEqual(first["url"], "https://antigravity.google/docs/install/?tab=cli")
            self.assertIn("agy login", first["body"])
            self.assertEqual(first["kind"], "todo")
            # A restart, a dry run and uncertain readings cannot clear or duplicate it.
            self.builds = Builds(self.db, self.chats, dispatch=lambda *a: None, pr_state=lambda work: "open")
            with mock.patch.object(chat_routes, "builds", return_value=self.builds):
                chat_routes.runner_claim("antigravity", caps, "secret", "1")
                for reason in ("cli-unavailable", "sign-in-unverified", "cli-missing", "sign-in-required"):
                    beat({"reason": reason}, "secret")
                self.assertEqual([i["id"] for i in notices.posted(12)], [first["id"]])
                notices.dismiss(12, first["id"])
                beat(missing, "secret")
                notices.after_post.assert_called_once()
                self.assertFalse(notices.posted(12))
                # Low quota is still a positive sign-in check. The next outage is new.
                beat({"reason": "quota-low"}, "secret")
                beat(missing, "secret")
                self.assertEqual(notices.after_post.call_count, 2)
                self.assertNotEqual(notices.posted(12)[0]["id"], first["id"])
                chat_routes.runner_claim("antigravity", caps, "secret", "")
                self.assertFalse(notices.posted(12))

    def test_antigravity_notice_failure_does_not_lose_a_successful_claim(self):
        with mock.patch.object(chat_routes, "builds", return_value=self.builds), \
                mock.patch.object(self.builds, "runner_work", return_value={"build": 123}) as claim, \
                mock.patch.object(notify_routes, "store", side_effect=RuntimeError), \
                mock.patch.object(chat_routes, "_log") as log:
            caps = {"worker_id": "test/antigravity-1", "model": "gemini-test (configured)"}
            self.assertEqual(chat_routes.runner_claim("antigravity", caps, "secret", ""), {"build": 123})
            claim.assert_called_once()
            log.assert_called_once()

    def test_studio_249_runner_probe_answers_without_recording_or_handing_out_a_build(self):
        self.builds.set_codex_slots(1, 2)
        queued = self.builds.start(self.chats.create("Synthetic")["id"], "work")
        before = self.builds._row(queued["id"])["status"]
        with mock.patch.object(chat_routes, "builds", return_value=self.builds):
            self.assertEqual(401, chat_routes.runner_probe("codex", x_dieter_build="wrong").status_code)
            self.assertEqual({"ok": True, "slots_setting": 2, "dry_run_claim": True},
                             chat_routes.runner_probe("codex", x_dieter_build="secret"))
        self.assertEqual(before, self.builds._row(queued["id"])["status"])
        self.assertFalse(self.builds._row(queued["id"]).get("claimed_by_worker"))
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM dieter_codex_workers").fetchone()[0])

    def test_studio_249_worker_probe_asks_on_the_claim_path(self):
        seen = []

        def opened(req, timeout=None):
            seen.append(req.full_url)
            return _Response({"ok": True})

        with mock.patch.object(worker, "DIETER", "https://dieter.example"), \
                mock.patch.object(worker.urllib.request, "urlopen", side_effect=opened):
            self.assertTrue(worker.probe())
        self.assertEqual(["https://dieter.example/chat/api/runners/codex/probe"], seen)

    def test_studio_249_dry_run_claim_answers_like_a_claim_without_taking_a_build(self):
        self.builds.set_codex_slots(1, 2)
        queued = self.builds.start(self.chats.create("Synthetic")["id"], "work")
        before = self.builds._row(queued["id"])["status"]
        caps = {"worker_id": "synthetic-pc-slot-1", "dieter_repo": True, "attempts": True, "slots": 2}
        with mock.patch.object(chat_routes, "builds", return_value=self.builds):
            refused = chat_routes.runner_claim("codex", caps, x_dieter_build="wrong", x_dieter_dry_run="1")
            self.assertEqual(401, refused.status_code)
            got = chat_routes.runner_claim("codex", caps, x_dieter_build="secret", x_dieter_dry_run="1")
        self.assertEqual({"ok": True, "dry_run": True, "build": None, "slots_setting": 2}, got)
        self.assertEqual(before, self.builds._row(queued["id"])["status"])
        self.assertFalse(self.builds._row(queued["id"]).get("claimed_by_worker"))
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM dieter_codex_workers").fetchone()[0])

    def test_studio_249_worker_preflight_sends_its_real_claim_as_a_dry_run(self):
        seen = []

        def opened(req, timeout=None):
            seen.append((req.full_url, req.get_header("X-dieter-dry-run"), json.loads(req.data or b"{}")))
            if req.full_url.endswith("/probe"):
                return _Response({"ok": True, "dry_run_claim": True})
            return _Response({"ok": True, "dry_run": True, "build": None})

        with mock.patch.object(worker, "DIETER", "https://dieter.example"), \
                mock.patch.object(worker.urllib.request, "urlopen", side_effect=opened):
            self.assertTrue(worker.probe())
        self.assertEqual("https://dieter.example/chat/api/runners/codex/claim", seen[1][0])
        self.assertEqual("1", seen[1][1])
        self.assertIn("worker_id", seen[1][2])  # the same capabilities a check-in sends

    def test_studio_249_worker_preflight_fails_when_the_claim_is_not_a_dry_run(self):
        for claim_answer in ({"build": 7}, {"error": "Not allowed."}):
            def opened(req, timeout=None, answer=claim_answer):
                if req.full_url.endswith("/probe"):
                    return _Response({"ok": True, "dry_run_claim": True})
                return _Response(answer)

            with mock.patch.object(worker.urllib.request, "urlopen", side_effect=opened):
                self.assertFalse(worker.probe())


class _Done:
    def __init__(self, code=0, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


class Studio249RollbackTests(unittest.TestCase):
    """A new worker file whose check-ins keep failing goes back to `.prev` by itself and is never installed again."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.object(worker, "HOME", self.home),
                      mock.patch.object(worker, "LOG", self.home / "w.log"),
                      mock.patch.object(worker, "REJECTED", set()),
                      mock.patch.dict(worker.CHECKINS, {"failures": 0, "first_failure": 0.0})):
            patch.start()
            self.addCleanup(patch.stop)
        self.clone = self.home / "clone"
        (self.clone / ".git").mkdir(parents=True)
        self.installed = self.home / "codex_build_worker.py"
        self.installed.write_text("old\n", encoding="utf-8")
        self.trial = self.home / worker.TRIAL_FILE_NAME

    def install_new(self, probe_code=0):
        def run(command, cwd, **kwargs):
            if command[-1] == "--probe":
                return _Done(code=probe_code)
            return _Done(out="new\n" if command[:2] == ["git", "show"] else "")
        return worker.self_update(run, self.clone, self.installed)

    def test_studio_249_an_installed_update_is_on_trial_until_it_checks_in(self):
        self.assertEqual("updated", self.install_new())
        self.assertTrue(self.trial.exists())
        self.assertEqual("", worker.note_checkin(True, now=1000.0))
        self.assertFalse(self.trial.exists())

    def test_studio_249_failing_checkins_after_an_update_roll_back_after_a_few_minutes(self):
        self.assertEqual("updated", self.install_new())
        rollbacks = []
        roll = lambda: rollbacks.append(1) or "rolled back"
        self.assertEqual("", worker.note_checkin(False, now=1000.0, rollback=roll))
        self.assertEqual("", worker.note_checkin(False, now=1060.0, rollback=roll))
        self.assertEqual("", worker.note_checkin(False, now=1120.0, rollback=roll))  # three, but under five minutes
        self.assertEqual([], rollbacks)
        self.assertEqual("rolled back", worker.note_checkin(False, now=1000.0 + worker.ROLLBACK_AFTER, rollback=roll))
        self.assertEqual([1], rollbacks)

    def test_studio_249_failing_checkins_without_an_update_never_roll_back(self):
        rollbacks = []
        for minute in range(20):
            worker.note_checkin(False, now=1000.0 + 60 * minute, rollback=lambda: rollbacks.append(1))
        self.assertEqual([], rollbacks)

    def test_studio_249_rollback_restores_prev_and_the_bad_file_is_never_reinstalled(self):
        self.assertEqual("updated", self.install_new())
        restarts = []
        ok_probe = lambda command, cwd, **kw: _Done(code=0)
        got = worker.roll_back(self.installed, runner=ok_probe, restart=lambda: restarts.append(1))
        self.assertEqual("rolled back", got)
        self.assertEqual([1], restarts)
        self.assertEqual("old\n", self.installed.read_text(encoding="utf-8"))
        self.assertFalse(self.trial.exists())
        worker.REJECTED.clear()  # a restart forgets the in-memory list; the file on disk still remembers
        probes = []

        def run(command, cwd, **kwargs):
            if command[-1] == "--probe":
                probes.append(command)
                return _Done()
            return _Done(out="new\n" if command[:2] == ["git", "show"] else "")

        self.assertEqual("rejected", worker.self_update(run, self.clone, self.installed))
        self.assertEqual([], probes)
        self.assertEqual("old\n", self.installed.read_text(encoding="utf-8"))
        self.assertFalse(worker.code_waiting(self.installed, fetch=lambda: "new\n"))
        self.assertTrue(worker.code_waiting(self.installed, fetch=lambda: "newer\n"))  # the next fix still installs

    def test_studio_249_no_rollback_when_dieter_itself_is_unreachable_or_a_build_runs(self):
        self.assertEqual("updated", self.install_new())
        restarts = []
        bad_probe = lambda command, cwd, **kw: _Done(code=1)
        got = worker.roll_back(self.installed, runner=bad_probe, restart=lambda: restarts.append(1))
        self.assertEqual("dieter unreachable", got)
        self.assertEqual("new\n", self.installed.read_text(encoding="utf-8"))
        (self.home / "codex-worker-build-active-slot-1").write_text("505")
        got = worker.roll_back(self.installed, runner=lambda *a, **k: _Done(), restart=lambda: restarts.append(1))
        self.assertEqual("busy", got)
        self.assertEqual([], restarts)
        self.assertEqual("new\n", self.installed.read_text(encoding="utf-8"))

    def test_studio_249_a_failed_probe_is_remembered_across_restarts(self):
        self.assertEqual("rejected", self.install_new(probe_code=1))
        worker.REJECTED.clear()
        self.assertEqual("rejected", self.install_new(probe_code=0))
        self.assertEqual("old\n", self.installed.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
