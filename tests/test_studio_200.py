"""The PC Codex worker follows Studio's slots setting and updates itself safely (Studio #200)."""

import importlib.util
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("codex_build_worker_200", ROOT / "scripts" / "codex_build_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class Done:
    def __init__(self, code=0, out=""):
        self.returncode = code
        self.stdout = out


class Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.value).encode()


class Studio200ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "slots.db"))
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

    def test_studio_200_checkin_tells_the_worker_the_slots_setting(self):
        self.assertEqual(1, self.builds.codex_work({"worker_id": "pc", "dieter_repo": True})["slots_setting"])
        self.builds.set_codex_slots(1, 2)
        got = self.builds.codex_work({"worker_id": "pc", "dieter_repo": True})
        self.assertEqual(2, got["slots_setting"])
        self.assertIsNone(got["build"])

    def test_studio_200_probe_answers_without_recording_or_handing_out_a_build(self):
        self.builds.set_codex_slots(1, 2)
        queued = self.builds.start(self.chats.create("Synthetic")["id"], "work")
        before = self.builds._row(queued["id"])["status"]
        with mock.patch.object(chat_routes, "builds", return_value=self.builds):
            self.assertEqual(401, chat_routes.codex_probe(x_dieter_build="wrong").status_code)
            self.assertEqual({"ok": True, "slots_setting": 2}, chat_routes.codex_probe(x_dieter_build="secret"))
        self.assertEqual(before, self.builds._row(queued["id"])["status"])
        self.assertFalse(self.builds._row(queued["id"]).get("claimed_by_worker"))
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM dieter_codex_workers").fetchone()[0])


class Studio200WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        patches = [mock.patch.object(worker, "HOME", self.home), mock.patch.object(worker, "LOG", self.home / "w.log"),
                   mock.patch.dict(worker.WANTED, {"slots": None}),
                   mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "secret", "DIETER_CODEX_SLOTS": "1"}),
                   mock.patch.object(worker, "REJECTED", set())]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        worker.DRAINING.clear()
        self.addCleanup(worker.DRAINING.clear)
        self.addCleanup(self.tmp.cleanup)

    def checkin_answer(self, value):
        with mock.patch.object(worker.urllib.request, "urlopen", lambda req, timeout: Response(value)):
            return worker.checkin()

    def test_studio_200_worker_switches_to_the_studio_setting_between_builds(self):
        self.assertEqual((None, "", "", ""), self.checkin_answer({"build": None, "slots_setting": 2}))
        self.assertEqual(2, worker.slots_change())
        restarts = []
        got = worker.apply_updates(code=False, restart=lambda: restarts.append(1))
        self.assertEqual("restarted", got)
        self.assertEqual([1], restarts)
        self.assertEqual(2, worker.slot_count())  # the saved setting wins over DIETER_CODEX_SLOTS=1
        self.assertIsNone(worker.slots_change())

    def test_studio_200_no_change_while_a_build_runs_or_when_dieter_sends_no_setting(self):
        self.checkin_answer({"build": None})  # an older Dieter: nothing to follow
        self.assertIsNone(worker.slots_change())
        self.checkin_answer({"build": None, "slots_setting": 2})
        (self.home / "codex-worker-build-active-slot-1").write_text("505")
        restarts = []
        self.assertEqual("busy", worker.apply_updates(code=False, restart=lambda: restarts.append(1)))
        self.assertEqual([], restarts)
        self.assertEqual(1, worker.slot_count())

    def test_studio_200_a_new_file_that_cannot_reach_dieter_never_replaces_the_old_one(self):
        clone = self.home / "clone"
        (clone / ".git").mkdir(parents=True)
        installed = self.home / "codex_build_worker.py"
        installed.write_text("old\n", encoding="utf-8")
        calls = []

        def run(command, cwd, **kwargs):
            calls.append(command)
            if command[-1] == "--probe":
                return Done(code=1)
            return Done(out="broken\n" if command[:2] == ["git", "show"] else "")

        self.assertEqual("rejected", worker.self_update(run, clone, installed))
        self.assertEqual("old\n", installed.read_text(encoding="utf-8"))
        self.assertFalse(installed.with_suffix(".py.new").exists())
        calls.clear()
        self.assertEqual("rejected", worker.self_update(run, clone, installed))
        self.assertNotIn("--probe", [c[-1] for c in calls])  # the same file isn't tried again
        self.assertFalse(worker.code_waiting(installed, fetch=lambda: "broken\n"))

    def test_studio_200_a_good_new_file_replaces_the_old_one_and_keeps_it_to_roll_back(self):
        clone = self.home / "clone"
        (clone / ".git").mkdir(parents=True)
        installed = self.home / "codex_build_worker.py"
        installed.write_text("old\n", encoding="utf-8")
        run = lambda command, cwd, **kw: Done(out="new\n" if command[:2] == ["git", "show"] else "")
        self.assertEqual("updated", worker.self_update(run, clone, installed))
        self.assertEqual("new\n", installed.read_text(encoding="utf-8"))
        self.assertEqual("old\n", installed.with_suffix(".py.prev").read_text(encoding="utf-8"))

    def test_studio_200_code_waiting_reads_main_without_a_clone(self):
        installed = self.home / "codex_build_worker.py"
        installed.write_text("same\n", encoding="utf-8")
        self.assertFalse(worker.code_waiting(installed, fetch=lambda: "same\n"))
        self.assertTrue(worker.code_waiting(installed, fetch=lambda: "newer\n"))

        def offline():
            raise OSError("offline")

        self.assertFalse(worker.code_waiting(installed, fetch=offline))

    def test_studio_200_slots_take_no_new_build_while_an_update_waits(self):
        stop, taken = threading.Event(), []

        def once(slot):
            taken.append(slot)
            stop.set()
            return None

        worker.DRAINING.set()
        waits = []
        stop.wait = lambda pause: (waits.append(pause), stop.set())
        worker.slot_loop(2, stop, once=once, pause=0)
        self.assertEqual([], taken)
        self.assertEqual([0], waits)
        worker.DRAINING.clear()
        stop.clear()
        worker.slot_loop(2, stop, once=once, pause=0)
        self.assertEqual([2], taken)


if __name__ == "__main__":
    unittest.main()
