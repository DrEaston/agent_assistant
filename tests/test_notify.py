"""Notifications (core/notify): one list of what's waiting on him, per person; posted items and live counts."""

import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from core.notify import store as notify_store
from core.notify.store import NotifyStore
from database import Database


class NotifyStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "notify.db"))
        self.db.init()
        self.store = NotifyStore(self.db)
        self.sources = list(notify_store._sources)
        notify_store._sources.clear()

    def tearDown(self):
        notify_store._sources[:] = self.sources
        self.tmp.cleanup()

    def test_page_and_refresh_share_one_notification_schema_setup(self):
        from concurrent.futures import ThreadPoolExecutor

        with patch.object(NotifyStore, "_repair_urls", wraps=NotifyStore._repair_urls) as repair:
            with ThreadPoolExecutor(max_workers=2) as pool:
                reads = list(pool.map(lambda _: NotifyStore(self.db).posted(1), range(2)))
            self.assertEqual([[], []], reads)
            repair.assert_called_once()

    def test_post_once_then_done_or_dismissed_for_good(self):
        first = self.store.post(1, "trainer", "recovery:1", "How are the legs?", url="/apps/trainer", push=True)
        again = self.store.post(1, "trainer", "recovery:1", "How are the legs today?")
        self.assertEqual(first, again)
        self.assertEqual([i["title"] for i in self.store.posted(1)], ["How are the legs today?"])
        self.store.done(1, "recovery:1")
        self.assertEqual(self.store.posted(1), [])
        self.assertIsNone(self.store.post(1, "trainer", "recovery:1", "How are the legs?"))  # never back
        other = self.store.post(1, "studio", "merge:5", "Ready to merge")
        self.assertTrue(self.store.dismiss(1, other))
        self.assertFalse(self.store.dismiss(1, other))
        self.assertEqual([i["title"] for i in self.store.recent(1)], ["Ready to merge", "How are the legs today?"])

    def test_items_wait_until_due(self):
        self.store.post(1, "trainer", "later", "Later", due_at=time.time() + 3600)
        self.assertEqual(self.store.posted(1), [])
        self.assertEqual(len(self.store.posted(1, now=time.time() + 7200)), 1)

    def test_one_persons_list_is_their_own(self):
        mine = self.store.post(1, "trainer", "recovery:1", "How are the legs?")
        self.store.post(2, "trainer", "recovery:1", "Someone else's")
        self.assertEqual([i["title"] for i in self.store.posted(1)], ["How are the legs?"])
        self.assertFalse(self.store.dismiss(2, mine))
        self.store.done(2, "recovery:1")
        self.assertEqual(len(self.store.posted(1)), 1)

    def test_live_sources_join_the_list_and_a_broken_one_is_skipped(self):
        notify_store.add_source("logbook", lambda user, admin: [{"title": f"for {user}", "url": "/logbook"}])
        notify_store.add_source("studio", lambda user, admin: [{"title": "admin only"}] if admin else [])
        notify_store.add_source("media", lambda user, admin: 1 / 0)
        self.store.post(1, "trainer", "recovery:1", "How are the legs?")
        items = self.store.for_you(1)
        self.assertEqual([(i["app_label"], i["title"], i["posted"]) for i in items],
                         [("Trainer", "How are the legs?", True), ("Logbook", "for 1", False)])
        self.assertEqual(self.store.count(1, admin=True), 3)
        self.assertEqual(self.store.for_you(None), [])

    def test_human_actionable_set_excludes_updates_and_agent_waits(self):
        self.store.post(1, "kitchen", "meal-plan:week", "Meals are ready", kind="meal-plan", push=True)
        self.store.post(1, "assistant", "usage:10", "Claude is at 10%", kind="usage_warning", push=True)
        self.store.post(1, "studio", "review:711", "Automated review is pending", kind="build-failure",
                        push=True, owner="agents")
        self.store.post(1, "studio", "question:310", "Which policy?", kind="question", push=True)
        self.assertEqual([item["key"] for item in self.store.for_you(1)], ["question:310"])
        self.assertEqual([item["key"] for item in self.store.to_push()], ["question:310"])

    def test_studio_question_route_is_repaired_for_list_and_push(self):
        self.store.post(1, "studio", "studio-q:152", "Choose a budget", url="/apps/issues/355",
                        kind="question", push=True)
        expected = "/apps/issues/questions?first=152"
        self.assertEqual(self.store.for_you(1)[0]["url"], expected)
        self.assertEqual(self.store.to_push()[0]["url"], expected)

        conn = self.db.connect()
        conn.execute("UPDATE dieter_notifications SET url = '/apps/issues/355' WHERE key = 'studio-q:152'")
        self.db._commit()
        self.assertEqual(self.store.for_you(1)[0]["url"], expected)
        self.assertEqual(self.store.to_push()[0]["url"], expected)

    def test_direct_notes_and_explicit_reminders_stay_actionable(self):
        self.store.post(1, "assistant", "note:status", "The installer needs Enter", kind="note", push=True)
        self.store.post(1, "assistant", "note:choice", "Choose one", kind="note", push=True,
                        options=["Keep", "Change"])
        self.store.post(1, "assistant", "claude-tools:1", "Reconnect Claude", kind="reminder")
        self.assertEqual([item["key"] for item in self.store.for_you(1)],
                         ["claude-tools:1", "note:choice", "note:status"])

    def test_answered_studio_notice_drops_out_before_push_or_refresh(self):
        from apps.issues.store import SCHEMA
        self.store._conn().executescript(SCHEMA)
        self.store._conn().execute("INSERT INTO studio_questions(id,report_id,question,answered_at) "
                                   "VALUES(7,1,'Which one?',CURRENT_TIMESTAMP)")
        self.store.post(1, "studio", "studio-q:7", "Which one?", kind="question", push=True)
        self.assertFalse(self.store.for_you(1))
        self.assertFalse(self.store.to_push())
        self.assertEqual(1, len(self.store.posted(1)))

    def test_attention_is_shared_by_list_count_push_and_digest(self):
        from core import now
        for key, app, kind, title in [
                ("social-week:1", "social", "review", "New drafts"),
                ("note:1", "assistant", "note", "Claude\u2019s reply is in."),
                ("note:2", "assistant", "note", "Research update: charts ready"),
                ("note:3", "studio", "note", "Build #14 succeeded"),
                ("note:4", "assistant", "note", "Research update: urgent security issue"),
                ("studio-q:1", "studio", "question", "Which theme?")]:
            self.store.post(1, app, key, title, kind=kind, push=True, url="/projects/7")
        notify_store.add_source("studio", lambda *_: [
            {"kind": "question", "key": "studio-q:1", "title": "Same question"},
            {"kind": "question", "key": "studio-q:2", "title": "Which font?", "url": "/apps/issues/questions?first=2"}])
        items = self.store.for_you(1)
        self.assertEqual(["studio-q:1", "note:4", "studio-q:2"], [i["key"] for i in items])
        self.assertTrue(items[0]["posted"])
        self.assertEqual(3, self.store.count(1))
        self.assertEqual({"note:4", "studio-q:1"}, {i["key"] for i in self.store.to_push()})
        data = now.build_now(builds=[], questions=[], for_you=items, startables=[])
        self.assertEqual(3, len(data["needs"]))
        self.assertIn("3 things", now.digest(data)[0])
        self.assertEqual({"/projects/7", "/apps/issues?show=done"}, {i["history_url"] for i in self.store.recent(1)})

    def test_replacing_older_items_of_a_kind(self):
        self.store.post(1, "trainer", "recovery:1", "Old", kind="recovery")
        self.store.post(1, "trainer", "recovery:2", "New", kind="recovery")
        self.store.done_kind(1, "recovery", keep_key="recovery:2")
        self.assertEqual([i["title"] for i in self.store.posted(1)], ["New"])

    def test_stricter_usage_warning_supersedes_looser_warning_in_same_window(self):
        base = "usage:anthropic:claude_code:Claude Code:allowance:weekly:reset:99"
        self.store.post(1, "assistant", base + ":25", "Claude plan is at 25%", kind="usage_warning")
        self.store.post(1, "assistant", base + ":10", "Claude plan is at 10%", kind="usage_warning")
        self.store.post(1, "assistant", base.replace("99", "100") + ":25", "Next window is at 25%",
                        kind="usage_warning")
        self.assertEqual({i["title"] for i in self.store.posted(1)},
                         {"Claude plan is at 10%", "Next window is at 25%"})

    def test_reconcile_clears_retired_coordination_and_stale_review_alerts(self):
        self.store.post(1, "studio", "coord:old", "Old coordination", kind="coordination")
        self.store.post(1, "studio", "review:565", "Pull request #565 waits for review", kind="build-failure")
        self.store.post(1, "studio", "build:current", "A current build failed", kind="build-failure")
        self.assertEqual(2, self.store.reconcile_open(1))
        self.assertEqual([i["title"] for i in self.store.posted(1)], ["A current build failed"])
        self.assertEqual(0, self.store.reconcile_open(1))

    def test_reconcile_consolidates_historic_social_review_rows(self):
        old = self.store.post(1, "social", "social-week:2026-12-07", "Old drafts", kind="review")
        current = self.store.post(1, "social", "social-week:2026-12-14", "Current queue", kind="review")
        self.store.post(2, "social", "social-week:2026-12-07", "Other person", kind="review")

        self.assertEqual(1, self.store.reconcile_open(1))

        self.assertEqual([item["id"] for item in self.store.posted(1)], [current])
        self.assertEqual([item["id"] for item in self.store.recent(1)], [old])
        self.assertEqual(1, len(self.store.posted(2)))

    def test_todo_items_can_be_finished_and_reopened_by_prefix(self):
        self.store.post(1, "assistant", "todo:28:2026-12-07", "Today: first", kind="todo")
        self.store.post(1, "assistant", "todo:28:2026-12-08", "Today: first again", kind="todo")
        self.store.done_prefix(1, "todo:28:")
        self.assertEqual(self.store.posted(1), [])
        self.store.reopen_prefix(1, "todo:28:")
        items = self.store.posted(1)
        self.assertEqual({item["todo_id"] for item in items}, {28})

    def test_live_overdue_todo_replaces_posted_today_representation(self):
        self.store.post(1, "assistant", "todo:28:2026-12-20", "Today: one task", kind="todo")
        notify_store.add_source("assistant", lambda _user, _admin: [
            {"title": "Overdue: one task", "todo_id": 28, "url": "/apps/assistant"},
            {"title": "Overdue: distinct task", "todo_id": 29, "url": "/apps/assistant"},
        ])

        items = self.store.for_you(1)

        self.assertEqual([item["title"] for item in items], ["Overdue: one task", "Overdue: distinct task"])
        self.assertEqual(2, self.store.count(1))

    def test_dismiss_prefix_supersedes_history_per_user(self):
        old = self.store.post(1, "social", "social-week:2026-12-07", "Old", kind="review")
        keep = self.store.post(1, "social", "social-week:2026-12-14", "Current", kind="review")
        self.store.post(2, "social", "social-week:2026-12-07", "Someone else's", kind="review")

        self.store.dismiss_prefix(1, "social-week:", keep_key="social-week:2026-12-14")

        self.assertEqual([item["id"] for item in self.store.posted(1)], [keep])
        self.assertEqual([item["id"] for item in self.store.recent(1)], [old])
        self.assertEqual(1, len(self.store.posted(2)))

    def test_refresh_tidies_in_the_background_at_most_every_ten_minutes(self):
        import threading
        ran, done = [], threading.Event()
        old = list(notify_store._refreshers)
        self.addCleanup(lambda: notify_store._refreshers.__setitem__(slice(None), old))
        notify_store._refreshers[:] = [("studio", lambda user: (ran.append(user), done.set()), 0)]
        notify_store._refreshed.clear()
        notify_store.refresh(7, now=1000)
        self.assertTrue(done.wait(5))
        notify_store.refresh(7, now=1300)          # 5 minutes later: not again
        notify_store.refresh(7, now=1700)          # over 10 minutes: again
        time.sleep(0.2)
        self.assertEqual(ran, [7, 7])
        notify_store.refresh(None)                 # nobody signed in: nothing

    def test_a_waiting_refresh_finishes_before_the_list(self):
        old = list(notify_store._refreshers)
        self.addCleanup(lambda: notify_store._refreshers.__setitem__(slice(None), old))
        notify_store._refreshed.clear()
        self.store.post(1, "studio", "merge:5", "Ready to merge: x", kind="merge")
        notify_store._refreshers[:] = [("studio", lambda user: self.store.done(user, "merge:5"), 2)]
        notify_store.refresh(1)
        self.assertEqual(self.store.posted(1), [])   # gone before the list is read

    def test_to_push_lists_due_unpushed_items(self):
        pushed = self.store.post(1, "trainer", "a", "Push me", push=True)
        self.store.post(1, "trainer", "b", "Quiet")
        self.assertEqual([i["title"] for i in self.store.to_push()], ["Push me"])
        self.store.mark_pushed(pushed)
        self.assertEqual(self.store.to_push(), [])


class NotifyPageTests(unittest.TestCase):
    """Through the app: Today's For you, the page, dismissing, the count; one person's items only."""

    @classmethod
    def setUpClass(cls):
        import secrets
        import uuid
        import warnings
        from datetime import datetime, timedelta

        from fastapi.testclient import TestClient

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.clients, cls.users = [], []
        for name in ("Notified", "Other"):
            user_id = api.db.create_user(f"notify-{uuid.uuid4().hex[:8]}@example.com", name, "x", "member")
            conn = api.db.connect()
            conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
            conn.commit()
            session = secrets.token_urlsafe(16)
            api.db.create_session(user_id, api.hash_session_token(session),
                                  (datetime.utcnow() + timedelta(days=1)).isoformat())
            client = TestClient(api.app)
            client.cookies.set(api.SESSION_COOKIE_NAME, session)
            cls.users.append(user_id)
            cls.clients.append(client)

    def test_for_you_on_today_and_the_page(self):
        store = self.api.notify_routes.store()
        item = store.post(self.users[0], "trainer", f"recovery:{time.time()}", "How are you recovering?",
                          url="/apps/trainer")
        mine, other = self.clients
        today = mine.get("/").text
        self.assertIn('aria-label="To do"', today)
        self.assertIn("How are you recovering?", today)
        self.assertNotIn("How are you recovering?", other.get("/").text)
        self.assertIn("How are you recovering?", mine.get("/notifications").text)
        self.assertGreaterEqual(mine.get("/notifications/api/count").json()["count"], 1)

        other.post(f"/notifications/{item}/dismiss")  # not theirs: nothing happens
        self.assertIn("How are you recovering?", mine.get("/notifications").text)
        mine.post(f"/notifications/{item}/dismiss")
        page = mine.get("/notifications").text
        self.assertIn("Dismissed", page)
        self.assertNotIn("How are you recovering?", mine.get("/").text)


    def test_a_chat_dieter_starts_keeps_its_question(self):
        """A recovery check-in opens Ask Dieter with Dieter's question; the model must see it."""
        from types import SimpleNamespace as NS

        from core.connector import chat
        from database import reset_current_user_id, set_current_user_id
        seen = []

        def model_call(system, messages, tools, effort):
            seen.append(messages)
            return NS(stop_reason="end_turn", content=[NS(type="text", text="Glad to hear it.")])
        token = set_current_user_id(self.users[0])
        try:
            chat.answer(self.api.DIETER_CHAT, "legs feel fine",
                        [{"role": "assistant", "content": "How are you recovering from yesterday's 8 × 1K?",
                          "opened": True}],
                        page_url="/apps/trainer", model_call=model_call)
        finally:
            reset_current_user_id(token)
        roles = [m["role"] for m in seen[0][:3]]  # the list grows with the reply after the call
        self.assertEqual(roles, ["user", "assistant", "user"])
        self.assertIn("8 × 1K", seen[0][1]["content"])
        from apps.trainer import connector as trainer_connector
        self.assertIn("trainer_save_recovery", [t["name"] for t in trainer_connector.tools().list()])


if __name__ == "__main__":
    unittest.main()


class ErrorLogTests(unittest.TestCase):
    def test_errors_are_kept_without_data(self):
        from core import errors
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Database(str(Path(tmp.name) / "errors.db"))
        db.init()
        old = dict(errors._state)
        self.addCleanup(errors._state.update, old)
        errors._state.update(db=db, ready=False)
        try:
            {}["missing_key"]
        except KeyError as exc:
            errors.record("tool demo", exc)
        try:
            raise ValueError("Curtis's private words")
        except ValueError as exc:
            errors.record("GET /memory", exc)
        logged = errors.recent()
        self.assertEqual([(e["where"], e["kind"]) for e in logged], [("GET /memory", "ValueError"),
                                                                     ("tool demo", "KeyError")])
        self.assertEqual(logged[0]["message"], "")  # not a code-level error: its words aren't kept
        self.assertIn("missing_key", logged[1]["message"])
        self.assertIn("test_errors_are_kept_without_data", logged[1]["code"])


class Studio368UrlTests(unittest.TestCase):
    def test_only_real_addresses_survive(self):
        from core.notify.store import clean_url
        self.assertEqual(clean_url("/apps/issues/5"), "/apps/issues/5")
        self.assertEqual(clean_url("https://github.com/x/y/pull/1"), "https://github.com/x/y/pull/1")
        self.assertEqual(clean_url("Start the Codex worker on the laptop."), "")
        self.assertEqual(clean_url("//evil.example"), "")

    def test_site_url_leaves_full_links_alone(self):
        from core.connector.tools import site_url
        self.assertEqual(site_url("https://github.com/a/b/pull/838"), "https://github.com/a/b/pull/838")
        self.assertTrue(site_url("/apps/issues/5").endswith("/apps/issues/5"))
        self.assertNotIn("askdieter.aiStart", site_url("Start it"))

    def test_site_url_defaults_to_deeter(self):
        from core.connector.tools import site_url

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual("https://deeter.ai/apps/recipes", site_url("/apps/recipes"))
