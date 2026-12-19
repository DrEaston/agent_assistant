"""Every build lane shows its pull request from the moment it opens, and never loses it (Studio #197)."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat import lanes
from core.chat import routes as chat_routes
from core.chat.builds import Builds, pr_in_text, pr_number
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio197ParsingTests(unittest.TestCase):
    def test_studio_197_pull_request_numbers_come_from_links_and_hashes(self):
        self.assertEqual(479, pr_number("https://github.com/DrEaston/agent_assistant/pull/479"))
        self.assertEqual(482, pr_number("#482"))
        self.assertEqual(482, pr_number("482"))
        self.assertEqual(482, pr_number(482))
        for empty in (None, "", 0, "soon", True, "https://github.com/DrEaston/agent_assistant"):
            self.assertIsNone(pr_number(empty))

    def test_studio_197_a_line_names_its_own_pull_request_not_one_it_waits_for(self):
        self.assertEqual(475, pr_in_text("Opened pull request #475; waiting for tests to pass and merge."))
        self.assertEqual(472, pr_in_text("Draft pull request #472 is open; CI is checking everything."))
        self.assertEqual(474, pr_in_text("CI passed and PR 474 merged; checking the live deployment."))
        self.assertEqual(470, pr_in_text("Merged main into PR #469, then opened PR #470", last=True))
        self.assertIsNone(pr_in_text("This waits for PR #471 to merge first."))
        self.assertIsNone(pr_in_text("Running the full suite before opening the pull request."))


class Studio197Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "prs.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *a: None, pr_state=lambda work: "open")
        patcher = mock.patch.object(chat_routes, "builds", return_value=self.builds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def running(self, lane, title="Synthetic build"):
        build = self.builds.start(self.chats.create(title)["id"], "work")
        model = {lanes.CODEX: "codex", lanes.CLAUDE_DUET: lanes.CLAUDE_DUET}.get(lane, "claude")
        self.builds._set(build["id"], status="working", model=model, builder_lane=lane)
        self.builds._start_execution(build["id"], lane,
                                     "workstation/slot-1" if lane == lanes.CODEX else f"{lane}-worker")
        return self.builds._row(build["id"])

    def work(self, build_id):
        row = self.builds._row(build_id)
        return dict(self.builds._conn().execute("SELECT * FROM dieter_build_work WHERE id = ?",
                                                (row["work_id"],)).fetchone())


class Studio197RecordTests(Studio197Base):
    def test_studio_197_every_lane_records_the_pull_request_when_its_progress_line_opens_it(self):
        for lane in (lanes.CODEX, lanes.CLAUDE, lanes.CLAUDE_DUET):
            build = self.running(lane)
            chat_routes.build_update(build["id"], {"progress": "Opened pull request #476; waiting for CI."},
                                     "secret", "", "")
            row = self.builds._row(build["id"])
            self.assertEqual((lane, "working", 476), (lane, row["status"], row["pull_request"]))
            timeline = {b["id"]: b for b in self.builds.timeline(1)["builds"]}
            self.assertEqual(476, timeline[build["id"]]["pull_request"])
            self.assertTrue(timeline[build["id"]]["running"])

    def test_studio_197_a_later_line_never_replaces_the_number_the_runner_sent(self):
        build = self.running(lanes.CODEX)
        chat_routes.build_update(build["id"], {"status": "working", "pull_request": 480}, "secret", "", "")
        self.builds.add_progress(build["id"], "Pull request #999 is open")
        self.assertEqual(480, self.builds._row(build["id"])["pull_request"])

    def test_studio_197_duet_link_is_kept_on_the_build_and_its_work(self):
        build = self.running(lanes.CLAUDE_DUET)
        chat_routes.build_update(build["id"], {
            "reply": "Shipped.", "title": "Synthetic", "what": "A change",
            "pull_request": "https://github.com/DrEaston/agent_assistant/pull/479",
            "branch": f"chat-{build['id']}-synthetic", "notes": "Done."}, "secret", "", "")
        self.assertEqual(479, self.builds._row(build["id"])["pull_request"])
        self.assertEqual(479, self.work(build["id"])["pull_request"])

    def test_studio_197_a_run_that_merged_its_own_pull_request_keeps_it_on_its_work(self):
        build = self.running(lanes.CODEX)
        chat_routes.build_update(build["id"], {
            "reply": "Merged and deployed.", "pull_request": None, "merged_pull_request": 478,
            "branch": f"chat-{build['id']}-synthetic", "notes": "PR #478 merged."}, "secret", "", "")
        self.assertEqual(478, self.builds._row(build["id"])["pull_request"])
        self.assertEqual(478, self.work(build["id"])["pull_request"])

    def test_studio_197_running_builds_match_their_open_pull_request_by_branch(self):
        mine, other, named = (self.running(lanes.CODEX), self.running(lanes.CLAUDE), self.running(lanes.CLAUDE_DUET))
        self.builds._set(named["id"], pull_request=300)
        pulls = [{"number": 476, "branch": f"chat-{mine['id']}-usage"},
                 {"number": 477, "branch": "someone-elses-branch"},
                 {"number": 478, "branch": f"chat-{named['id']}-x"}]
        self.assertEqual(1, self.builds.match_open_pulls(1, pulls))
        self.assertEqual(476, self.builds._row(mine["id"])["pull_request"])
        self.assertIsNone(self.builds._row(other["id"])["pull_request"])
        self.assertEqual(300, self.builds._row(named["id"])["pull_request"])

    def test_studio_197_open_pull_requests_carry_their_branch(self):
        class Reply:
            status_code = 200

            def json(self):
                return [{"number": 7, "title": "A", "html_url": "u", "draft": False, "head": {"ref": "chat-9-a"}}]

        chat_builds._PR_CACHE.update(at=0.0, items=[])
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "t"}), mock.patch("httpx.get", return_value=Reply()):
            self.assertEqual("chat-9-a", chat_builds.open_pull_requests(now=1000)[0]["branch"])
        chat_builds._PR_CACHE.update(at=0.0, items=[])


class Studio197BackfillTests(Studio197Base):
    def test_studio_197_backfill_fills_builds_and_work_without_moving_their_times(self):
        build = self.running(lanes.CLAUDE_DUET)
        chat_routes.build_update(build["id"], {"reply": "Shipped.", "branch": f"chat-{build['id']}-x",
                                               "notes": "Finished."}, "secret", "", "")
        lines = [{"at": 1.0, "line": "Opened pull request #475; waiting for tests."},
                 {"at": 2.0, "line": "This waits for PR #471 to merge."}]
        conn = self.builds._conn()
        conn.execute("UPDATE dieter_chat_builds SET pull_request = NULL, progress = ?, updated_at = 1000 WHERE id = ?",
                     (json.dumps(lines), build["id"]))
        work_id = self.builds._row(build["id"])["work_id"]
        conn.execute("UPDATE dieter_build_work SET pull_request = NULL, state = 'merged', updated_at = ? WHERE id = ?",
                     (time.time() - 60, work_id))
        orphan = conn.execute("INSERT INTO dieter_build_work (user_id, origin, origin_id, branch, pull_request, notes, "
                              "created_at, updated_at, state) VALUES (1, 'chat', 99, 'chat-99-x', NULL, "
                              "'PR #473 merged and deployed.', 1, ?, 'merged')", (time.time() - 30,)).lastrowid
        self.db._commit()
        before = {r["id"]: r["updated_at"] for r in conn.execute("SELECT id, updated_at FROM dieter_build_work")}

        self.assertEqual(3, self.builds.backfill_pull_requests(1))
        self.assertEqual(475, self.builds._row(build["id"])["pull_request"])
        self.assertEqual(1000, self.builds._row(build["id"])["updated_at"])
        works = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM dieter_build_work")}
        self.assertEqual((475, 473), (works[work_id]["pull_request"], works[orphan]["pull_request"]))
        self.assertEqual(before, {i: w["updated_at"] for i, w in works.items()})
        markers = self.builds.timeline(1)["markers"]
        self.assertEqual([475, 473], [m["pull_request"] for m in markers])
        self.assertEqual(0, self.builds.backfill_pull_requests(1))  # once filled, nothing more to do


if __name__ == "__main__":
    unittest.main()
