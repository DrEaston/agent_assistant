"""The laptop worker's claims reach Dieter again after the shared runner path (Studio #249). The #218 rollout moved
the worker's check-in to /chat/api/runners/codex/claim, but sign-in still guarded that path: without a session the
request was sent to /login, the worker read the sign-in page as its answer and every claim failed to parse. The
runner routes check DIETER_BUILD_TOKEN themselves, like /chat/api/codex/, and the updater's probe now asks on the same
path, so a worker whose claims can't get past sign-in is never installed. Made-up data only."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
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

    def test_studio_249_runner_probe_answers_without_recording_or_handing_out_a_build(self):
        self.builds.set_codex_slots(1, 2)
        queued = self.builds.start(self.chats.create("Synthetic")["id"], "work")
        before = self.builds._row(queued["id"])["status"]
        with mock.patch.object(chat_routes, "builds", return_value=self.builds):
            self.assertEqual(401, chat_routes.runner_probe("codex", x_dieter_build="wrong").status_code)
            self.assertEqual({"ok": True, "slots_setting": 2}, chat_routes.runner_probe("codex", x_dieter_build="secret"))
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


if __name__ == "__main__":
    unittest.main()
