"""The Now screen (core/now.py): order, minutes and sections. Made-up items only."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant import board
from core import now
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class NowTests(unittest.TestCase):
    def test_studio_064_running_builds_show_the_assigned_runner(self):
        data = now.build_now(builds=[{"chat_id": 1, "status": "working", "model": "codex"},
                                     {"chat_id": 2, "status": "working", "model": "claude"}],
                             questions=[], for_you=[], startables=[])
        self.assertEqual([item["runner"] for item in data["running"]], ["Codex", "Claude"])

    def test_needs_you_goes_quickest_first_with_a_total(self):
        data = now.build_now(builds=[], questions=[{"project_id": 1, "project": "Alpha", "question": "Ship it?", "since": 5}],
                             for_you=[{"title": "Ready to merge: a plan for X", "kind": "merge", "url": "/p", "created_at": 1},
                                      {"title": "How are you recovering?", "kind": "recovery", "url": "/r", "created_at": 2},
                                      {"title": "Today: pay bill", "kind": "todo", "url": "/t", "created_at": 3},
                                      {"title": "Ready to merge: a darker page", "kind": "merge", "url": "/q", "created_at": 4}],
                             startables=[])
        self.assertEqual([i["title"] for i in data["needs"]],
                         ["How are you recovering?", "Alpha", "Ready to merge: a darker page",
                          "Ready to merge: a plan for X", "Today: pay bill"])
        self.assertEqual(data["needs_summary"], "5 things, about 16 min")
        self.assertTrue(data["needs"][3]["merge"])

    def test_project_questions_in_for_you_are_not_listed_twice(self):
        data = now.build_now(builds=[], questions=[{"project_id": 1, "project": "Alpha", "question": "Q?"}],
                             for_you=[{"title": "Alpha: Q?", "kind": "question", "key": "ask:1:abc"}], startables=[])
        self.assertEqual(len(data["needs"]), 1)

    def test_running_and_ready_to_start(self):
        data = now.build_now(builds=[{"chat_id": 4, "title": "Studio #64: Now", "status": "working", "created_at": 1000}],
                             for_you=[], questions=[], now=1000 + 360,
                             startables=[{"id": 64, "title": "Studio #64: Now"}, {"id": 70, "title": "Studio #70: Other",
                                         "priority": "high"}])
        self.assertEqual(data["running"][0]["status"], "working 6 min")
        self.assertEqual([s["id"] for s in data["ready"]], [70])  # #64 is already running
        self.assertEqual(data["needs_summary"], "")

    def test_studio_090_next_up_is_limited_and_done_today_is_plain(self):
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[
            {"id": n, "title": f"Studio #{n}", "priority": "normal"} for n in range(1, 6)], completed=[
            {"chat_id": 8, "title": "Studio #8: Finished", "model": "codex", "pull_request": 250}])
        self.assertEqual([item["id"] for item in data["ready"]], [1, 2, 3])
        self.assertEqual(data["done"][0]["runner"], "Codex")
        self.assertEqual(data["done"][0]["pull_request"], 250)

    def test_next_up_says_what_work_needs_and_which_runner_can_take_it(self):
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[
            {"id": 1, "title": "Ordinary Dieter work"},
            {"id": 2, "title": "Live data work", "execution_requirements": ["dieter_connector"]},
            {"id": 3, "title": "Local work", "execution_requirements": ["pc_repo", "dieter_connector"]},
        ])
        self.assertEqual([(item["runner"], item["needs"]) for item in data["ready"]], [
            ("Claude or Codex", ""),
            ("Codex on your PC", "Dieter access"),
            ("Codex on your PC", "a repo on your PC and Dieter access"),
        ])


class TimelineTests(unittest.TestCase):
    def setUp(self):
        from core.chat.builds import Builds
        from core.chat.store import ChatStore

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "timeline.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(self.token))
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)

    def _build(self, model="codex"):
        chat = self.chats.create("Timeline test")
        now_at = time.time()
        cursor = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, model, created_at, updated_at) "
            "VALUES (?, 1, 'Test', 'working', ?, ?, ?)", (chat["id"], model, now_at - 60, now_at - 60))
        self.db._commit()
        self.builds._start_execution(cursor.lastrowid, model, "workstation/slot-1")
        return cursor.lastrowid

    def test_studio_127_timeline_uses_achievement_and_keeps_running_bars_open(self):
        now_at = time.time()
        shipped, asked, running = self._build(), self._build("claude"), self._build()
        self.builds._set(shipped, status="replied", outcome="shipped", report_id=127, updated_at=now_at - 10)
        self.builds._set(asked, status="replied", outcome="needs_curtis", question="Choose", updated_at=now_at - 5)
        result = self.builds.timeline(1, since=now_at - 3600, now=now_at)
        by_id = {row["id"]: row for row in result["builds"]}
        self.assertEqual(by_id[shipped]["outcome"], "shipped")
        self.assertEqual(by_id[asked]["outcome"], "asked")
        self.assertTrue(by_id[running]["running"])
        self.assertEqual(by_id[running]["end"], by_id[running]["start"] + 1)

    def test_studio_147_duration_estimate_uses_completed_history(self):
        ended = time.time()
        build = self._build("codex")
        self.builds._set(build, status="replied", created_at=ended - 600, updated_at=ended)
        self.assertEqual(self.builds.duration_estimates(1)["codex"], 10)

    def test_studio_281_duration_samples_keep_antigravity_separate(self):
        ended = time.time()
        # _set stamps updated_at itself. Database setup time is not part of either sample.
        for lane, seconds in (("antigravity", 600), ("deepseek", 420)):
            build = self._build("codex")
            with mock.patch("core.chat.builds.time.time", return_value=ended):
                self.builds._set(build, status="replied", builder_lane=lane, created_at=ended - seconds)
        samples = self.builds.duration_samples(1)
        self.assertAlmostEqual(samples["antigravity"][0], 10.0, places=1)
        self.assertEqual(samples["deepseek"], [7.0])
        self.assertEqual(samples["codex"], [])

    def test_studio_181_timeline_identifies_each_builder_once(self):
        duet = self._build("claude")
        code = self._build("claude")
        codex = self._build("codex")
        self.builds._set(duet, builder_lane="claude_duet")

        rows = {row["id"]: row for row in self.builds.timeline(1)["builds"]}

        self.assertEqual(rows[duet]["builder"], "claude_duet")
        self.assertEqual(rows[code]["builder"], "claude_code")
        self.assertEqual(rows[codex]["builder"], "codex")

    def test_studio_182_released_builds_are_not_shown_as_failed(self):
        released, failed = self._build("claude"), self._build("codex")
        self.builds._set(released, builder_lane="claude_duet")
        self.builds._set(failed, status="failed")
        self.builds._conn().execute("UPDATE dieter_chat_builds SET claimed_by_worker='w', lease_token='t', "
                                    "lease_until=?, status='working' WHERE id=?", (time.time() + 600, released))
        self.db._commit()

        self.assertTrue(self.builds.duet_release(released, "t", "w", "needs his laptop"))
        rows = {row["id"]: row for row in self.builds.timeline(1)["builds"]}

        self.assertEqual(rows[released]["outcome"], "released")
        self.assertEqual(rows[failed]["outcome"], "failed")

    def test_studio_210_pull_request_markers_name_their_build_without_guessing(self):
        matched, unrelated = self._build("codex"), self._build("claude")
        conn = self.builds._conn()
        now_at = time.time()
        work = conn.execute(
            "INSERT INTO dieter_build_work (user_id, origin, origin_id, pull_request, state, created_at, updated_at) "
            "VALUES (1, 'chat', 1, 501, 'merged', ?, ?)", (now_at - 20, now_at - 10)).lastrowid
        conn.execute("UPDATE dieter_chat_builds SET work_id=? WHERE id=?", (work, matched))
        conn.execute(
            "INSERT INTO dieter_build_work (user_id, origin, origin_id, pull_request, state, created_at, updated_at) "
            "VALUES (1, 'chat', 999, 502, 'merged', ?, ?)", (now_at - 20, now_at - 9))
        self.db._commit()

        markers = {marker["pull_request"]: marker for marker in self.builds.timeline(1, now=now_at)["markers"]}

        self.assertEqual(markers[501]["build_id"], matched)
        self.assertIsNone(markers[502]["build_id"])
        self.assertNotEqual(markers[501]["build_id"], unrelated)

    def test_studio_281_timeline_lists_only_live_configured_codex_slots(self):
        with mock.patch.object(self.builds, "codex_slots", return_value=[{
                "machine": "workstation", "capacity": 2,
                "slots": [{"slot": 1}, {"slot": 2}, {"slot": 3}]}]):
            result = self.builds.timeline(1)
        self.assertEqual([lane["key"] for lane in result["active_lanes"]], [
            "codex:workstation:slot-1", "codex:workstation:slot-2"])


class ProjectedWorkTests(unittest.TestCase):
    def test_studio_147_separates_ready_running_blocked_and_unknown_estimates(self):
        data = now.build_now(builds=[{"chat_id": 1, "title": "Studio #7: Running", "status": "working", "model": "codex", "created_at": 1}],
                             questions=[], for_you=[], startables=[], duration_estimates={"claude": 12}, reports=[
            {"id": 7, "title": "Running", "priority": "normal", "blocked_by": [], "age_days": 1},
            {"id": 8, "title": "Ready", "priority": "high", "blocked_by": [], "age_days": 2,
             "execution_requirements": ["pc_repo"]},
            {"id": 9, "title": "Blocked", "priority": "normal", "blocked_by": [7], "age_days": 5},
        ], now=100)
        projection = data["projection"]
        self.assertEqual([item["id"] for item in projection["projected"]], [7, 8])
        self.assertEqual(projection["projected"][0]["estimate_text"], "roughly 12 min (estimate)")
        self.assertEqual(projection["projected"][1]["estimate_text"], "duration unknown")
        self.assertEqual((projection["blocked"][0]["id"], projection["blocked"][0]["waiting_days"]), (9, 5))
        self.assertEqual(projection["blocked"][0]["dependency_links"][0]["url"], "/apps/issues/7")
        self.assertEqual(projection["capacity"], ["Claude: 3 of 3 slots idle", "Codex: busy"])


class PageTests(unittest.TestCase):
    def test_worker_mismatch_is_visible_before_collapsed_lane_details(self):
        from types import SimpleNamespace

        from apps.issues import routes as studio

        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        warning = now.capability_warning("build #9", ["a GPU", "the Dieter connector"], True)
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[])
        html = studio.render("studio_now.html", request, now=data, builds_ready=True,
                             always_on={"on": True, "idle_warning": warning}).body.decode()
        self.assertIn("one PC online with a GPU and the Dieter connector", html)
        self.assertLess(html.index(warning), html.index("Google Cloud cost"))

    def test_page_renders_all_three_sections(self):
        from types import SimpleNamespace

        from apps.issues import routes as studio

        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))

        data = now.build_now(
            builds=[{"chat_id": 4, "title": "Studio #9: A thing", "status": "starting", "created_at": 1}],
            for_you=[{"title": "Ready to merge: a change", "kind": "merge", "url": "/pr"}],
            questions=[{"project_id": 2, "project": "Alpha", "question": "Ship it?"}],
            startables=[{"id": 3, "title": "Studio #3: Other", "status": "New", "execution_requirements": ["dieter_connector"],
                         "start_url": "/apps/issues/3/start?then=now"}],
            reports=[{"id": 3, "title": "Studio #3: Other", "status": "open", "status_label": "New",
                      "priority": "normal", "blocked_by": [], "open_questions": 0,
                      "execution_requirements": ["dieter_connector"], "area": "Studio"}])
        html = studio.render("studio_now.html", request, title="Now", now=data, builds_ready=True, current="/apps/issues/now",
                            stuck=["Studio #4: Broken"],
                            lanes=[{"key": "codex", "label": "Codex", "paused": False, "active": 0, "slots": 2, "detail": "Online on PC"},
                                   {"key": "antigravity", "label": "Antigravity", "paused": False, "active": 0, "slots": 2, "detail": "Pulls assigned or unassigned queue items"}],
                            always_on={"on": True, "paused": "Paused: Claude plan limit, resumes ~14:30",
                                       "runner_preference": "codex", "background_preference": "codex"}).body.decode()
        for text in ("Running now", "Waiting on you", "Done today", "Keep Claude working", "/apps/issues/now/keep-working", "Turn off",
                     "Build lanes", "/apps/issues/now/lane-pause", "Antigravity", "Paused: Claude plan limit, resumes ~14:30",
                     "Skipped until you look", "Studio #4: Broken", "Ship it?", "Merge", "Studio #9", "Start next",
                     "/apps/issues/start-next", "/apps/issues/now/answer", "Codex on your PC", "Needs Dieter access"):
            self.assertIn(text, html)
        for text in ("Build timeline", "Last 2 h", "Last 6 h", "Today", "7 days", "Shipped", "Checked/closed",
                     "Asked Curtis", "Empty", "Failed", "/static/ui/dieter-timeline.js"):
            self.assertIn(text, html)
        self.assertIn("Coming up", html)
        self.assertNotIn("Next up", html)
        self.assertNotIn("Projected work", html)
        self.assertNotIn("Queue all", html)  # only one thing is ready
        self.assertNotIn("Start now", html)

    def test_waiting_on_you_first_keeps_body_and_buttons(self):
        from types import SimpleNamespace

        from apps.issues import routes as studio

        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        items = [{"title": "Report ready", "kind": "report", "sub": "Short sub", "body": "Full explanation here",
                  "id": 7, "posted": True, "app_label": "Studio", "url": "/r"},
                 {"title": "Pick one", "kind": "question", "body": "Which?", "id": 8, "posted": True,
                  "option_list": ["Red", "Blue"], "url": "/q"}]
        data = now.build_now(builds=[], for_you=items, questions=[], startables=[])
        first = data["needs"][0]
        self.assertEqual(first["body"], "Full explanation here")
        self.assertEqual(first["sub"], "Short sub")
        self.assertEqual(first["badge"], "Read & clear")
        self.assertEqual(data["needs"][1]["badge"], "Decision needed")
        html = studio.render("studio_now.html", request, title="Now", now=data, builds_ready=False, current="/apps/issues/now",
                             always_on={"on": True}).body.decode()
        self.assertLess(html.index("Waiting on you"), html.index("Running now"))
        for text in ("Full explanation here", "/notifications/7/dismiss", "/notifications/8/answer", 'value="Blue"'):
            self.assertIn(text, html)
        self.assertNotIn("CPU ?", html)
        empty = studio.render("studio_now.html", request, title="Now", now=now.build_now(builds=[], for_you=[], questions=[], startables=[]),
                              builds_ready=False, current="/apps/issues/now", always_on={"on": True}).body.decode()
        self.assertIn("All clear", empty)

    def test_queue_all_shows_with_several_ready(self):
        from types import SimpleNamespace

        from apps.issues import routes as studio

        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))

        data = now.build_now(builds=[], for_you=[], questions=[], startables=[
            {"id": 3, "title": "Studio #3: A", "status": "New"}, {"id": 4, "title": "Studio #4: B", "status": "New"}])
        html = studio.render("studio_now.html", request, title="Now", now=data, builds_ready=True, current="/apps/issues/now",
                            stuck=[],
                            always_on={"on": False, "paused": "", "runner_preference": "claude", "background_preference": "claude"}).body.decode()
        self.assertIn("Turn on", html)
        self.assertNotIn("Usage credits are on", html)
        self.assertEqual((html.count("Start next"), html.count("Queue all")), (1, 1))


class OpenQuestionsTests(unittest.TestCase):
    def test_board_lists_unanswered_questions(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "b.db"))
            db.init()
            token = set_current_user_id(1)
            try:
                store, notify = board.Board(db), NotifyStore(db)
                pid = db.add_project("Alpha", "")
                store.ask(notify, pid, "Which one?")
                self.assertEqual([q["question"] for q in store.open_questions()], ["Which one?"])
                store.answer(notify, pid, "That one")
                self.assertEqual(store.open_questions(), [])
            finally:
                reset_current_user_id(token)

    def test_claudes_minutes_are_used_and_added_up(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "m.db"))
            db.init()
            token = set_current_user_id(1)
            try:
                store, notify = board.Board(db), NotifyStore(db)
                pid = db.add_project("Alpha", "")
                store.ask(notify, pid, "Which one?", minutes=7)
                notify.post(1, "studio", "merge:9", "Ready to merge: a change", kind="merge", minutes=12)
                data = now.build_now(builds=[], questions=store.open_questions(), for_you=notify.posted(1), startables=[])
                self.assertEqual(sorted(i["minutes"] for i in data["needs"]), [7, 12])
                self.assertEqual(data["needs_summary"], "2 things, about 19 min")
                store.ask(notify, pid, "Another?", minutes="nonsense")
                self.assertEqual(store.open_questions()[0]["minutes"], None)  # falls back to the default
            finally:
                reset_current_user_id(token)

    def test_older_tables_get_the_minutes_column(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "o.db"))
            db.init()
            conn = db.connect()
            conn.execute("CREATE TABLE dieter_notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
                         "app TEXT NOT NULL, kind TEXT DEFAULT '', key TEXT NOT NULL, title TEXT NOT NULL, body TEXT DEFAULT '', "
                         "url TEXT DEFAULT '', created_at REAL, due_at REAL, push INTEGER DEFAULT 0, pushed_at REAL, "
                         "done_at REAL, dismissed_at REAL, UNIQUE (user_id, key))")
            db._commit()
            notify = NotifyStore(db)
            notify.post(1, "studio", "merge:1", "x", kind="merge", minutes=4)
            self.assertEqual(notify.posted(1)[0]["minutes"], 4)


if __name__ == "__main__":
    unittest.main()


class DailyPushTests(unittest.TestCase):
    ZONE = "America/Phoenix"

    def _ts(self, hour, minute=0):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime(2026, 12, 7, hour, minute, tzinfo=ZoneInfo(self.ZONE)).timestamp()

    def test_slots(self):
        self.assertIsNone(now.due_slot(self._ts(8, 59), self.ZONE))
        self.assertEqual(now.due_slot(self._ts(9), self.ZONE)[1], "09:00")
        self.assertEqual(now.due_slot(self._ts(13), self.ZONE)[1], "12:30")
        self.assertEqual(now.due_slot(self._ts(18), self.ZONE)[1], "17:30")
        self.assertIsNone(now.due_slot(self._ts(21), self.ZONE))

    def test_digest_text(self):
        data = {"needs": [{"kind": "question", "title": "Alpha", "minutes": 2}, {"kind": "recovery", "title": "R", "minutes": 1}]}
        self.assertEqual(now.digest(data)[:2], ("2 things need you, about 3 min", "Alpha and 1 more"))
        self.assertEqual(now.digest({"needs": [{"kind": "todo", "title": "T", "minutes": None}]})[0], "1 thing needs you")
        self.assertIsNone(now.digest({"needs": []}))

    def test_false_stale_digest_uses_only_current_human_actions(self):
        data = now.build_now(builds=[], questions=[], startables=[], for_you=[])
        self.assertIsNone(now.digest(data))

    def test_sends_once_per_slot_and_only_when_the_list_changed(self):
        from core.notify import push as push_module
        sent = []
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name) / "d.db")
        p = push_module.Push(db, NotifyStore(db), sender=lambda *a: 201)
        p.send = lambda *a, **k: sent.append(a) or 1
        one = {"needs": [{"kind": "question", "title": "Alpha", "minutes": 2}]}
        two = {"needs": one["needs"] + [{"kind": "recovery", "title": "R", "minutes": 1}]}
        self.assertFalse(now.push_digest(p, 1, one, self._ts(8), self.ZONE))  # too early
        self.assertFalse(now.push_digest(p, 1, {"needs": []}, self._ts(9), self.ZONE))  # nothing waiting
        self.assertTrue(now.push_digest(p, 1, one, self._ts(9), self.ZONE))
        self.assertFalse(now.push_digest(p, 1, two, self._ts(10), self.ZONE))  # same slot, already sent
        self.assertFalse(now.push_digest(p, 1, one, self._ts(13), self.ZONE))  # list unchanged since the last push
        self.assertTrue(now.push_digest(p, 1, two, self._ts(13), self.ZONE))
        self.assertEqual(len(sent), 2)


class OpenPullRequestsTests(unittest.TestCase):
    def test_pulls_are_listed_and_cached(self):
        import os
        from unittest import mock

        from core.chat import builds

        class Reply:
            status_code = 200

            def json(self):
                return [{"number": 7, "title": "A change", "html_url": "https://github.com/x/y/pull/7", "draft": True}]

        builds._PR_CACHE.update(at=0.0, items=[])
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "t"}), mock.patch("httpx.get", return_value=Reply()) as get:
            first = builds.open_pull_requests(now=1000)
            builds.open_pull_requests(now=1030)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(first, [{"number": 7, "title": "A change", "url": "https://github.com/x/y/pull/7", "draft": True,
                                  "branch": ""}])
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[], pulls=first)
        self.assertEqual(data["pulls"][0]["number"], 7)
        builds._PR_CACHE.update(at=0.0, items=[])

    def test_no_token_means_no_list(self):
        import os
        from unittest import mock

        from core.chat import builds

        builds._PR_CACHE.update(at=0.0, items=[])
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": ""}):
            self.assertEqual(builds.open_pull_requests(now=5000), [])
        builds._PR_CACHE.update(at=0.0, items=[])
class PreviewQuestionTests(unittest.TestCase):
    def test_existing_studio_question_links_to_preview(self):
        item = {"app": "studio", "kind": "question",
                "title": "#68: Look at the Trainer preview for PR #206: OK to merge?"}
        result = now.build_now(builds=[], questions=[], for_you=[item], startables=[])
        self.assertEqual(result["needs"][0]["preview"],
                         "https://pr-206---dieter-preview-2hu6ba6ata-uc.a.run.app")


class TimelineSwipeTests(unittest.TestCase):
    def test_studio_304_timeline_pauses_while_hidden_and_refreshes_when_visible(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn('setInterval(() => { if (!document.hidden) load(); }, 15000)', js)
        self.assertIn('document.addEventListener("visibilitychange"', js)
        self.assertGreaterEqual(js.count("if (!document.hidden) load()"), 2)

    def test_dragging_right_shows_earlier_hours(self):
        # pan counts hours back from now, so a rightward drag (positive clientX change) must increase it.
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn("pan = Math.max(0, pan + (event.clientX - lastX)", js)

    def test_studio_181_every_builder_has_one_named_row(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn('[["claude_duet", "Claude Duet"], ["claude_code", "Claude Code"], ["antigravity", "Antigravity"], ["deepseek", "DeepSeek"]]', js)
        self.assertIn('if (!groups.has(key) && key !== "codex") groups.set(key', js)
        self.assertIn('lane.key.startsWith("codex")', js)
        self.assertNotIn("build.stack", js)

    def test_studio_281_antigravity_has_a_named_history_lane(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn('["antigravity", "Antigravity"]', js)

    def test_studio_182_released_has_its_own_colour_and_key(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        css = (root / "core/ui/static/dieter.css").read_text()
        page = (root / "apps/issues/templates/studio_now.html").read_text()
        self.assertEqual(css.count(".timeline-key-released, .timeline-build-released"), 2)  # light and dark
        self.assertIn('<span class="timeline-key-released">Released</span>', page)

    def test_studio_210_markers_attach_to_build_bars_and_group_close_merges(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn("buildPositions.set(build.id", js)
        self.assertIn("buildPositions.get(build.build_id) || []", js)
        self.assertIn("marker.time >= item.start && marker.time <= item.end", js)
        self.assertIn("position ? { ...marker", js)
        self.assertIn("}).filter(Boolean)", js)
        self.assertIn("previous.target === marker.target", js)
        self.assertIn("expandedMarkers === key", js)
        self.assertIn("agent_assistant/pull/${marker.pull_request}", js)

    def test_studio_281_mobile_timeline_uses_phone_width_and_taller_bars(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        js = (root / "core/ui/static/dieter-timeline.js").read_text()
        css = (root / "core/ui/static/dieter.css").read_text()
        self.assertIn("root.getBoundingClientRect().width", js)
        self.assertIn("new ResizeObserver(() => draw()).observe(root)", js)
        self.assertIn("ROW = mobile ? 44 : 30", js)
        self.assertIn("data.active_lanes || []", js)
        self.assertIn("key !== \"codex\"", js)
        self.assertIn(".timeline-chart:not(.forecast-chart) { min-height: 360px; }", css)

    def test_studio_284_timeline_omits_labels_that_do_not_fit_their_bars(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1] / "core/ui/static/dieter-timeline.js").read_text()
        self.assertIn("labelWidth = buildLabel.length", js)
        self.assertIn("if (width >= labelWidth)", js)
        self.assertNotIn("bx + width + 4", js)
