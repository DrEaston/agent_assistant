"""The Now screen (apps/assistant/now.py): order, minutes and sections. Made-up items only."""

import tempfile
import unittest
from pathlib import Path

from apps.assistant import board, now
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class NowTests(unittest.TestCase):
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


class PageTests(unittest.TestCase):
    def test_page_renders_all_three_sections(self):
        from apps.assistant import pages

        data = now.build_now(
            builds=[{"chat_id": 4, "title": "Studio #9: A thing", "status": "starting", "created_at": 1}],
            for_you=[{"title": "Ready to merge: a change", "kind": "merge", "url": "/pr"}],
            questions=[{"project_id": 2, "project": "Alpha", "question": "Ship it?"}],
            startables=[{"id": 3, "title": "Studio #3: Other", "status": "New", "start_url": "/apps/issues/3/start?then=now"}])
        html = pages.render("assistant_now.html", title="Now", now=data, builds_ready=True, current="/apps/assistant/now",
                            page_url="/apps/assistant/now").body.decode()
        for text in ("Needs you", "Ship it?", "Open pull request", "Running", "Studio #9", "Start now",
                     "/apps/issues/3/start?then=now", "/apps/assistant/now/answer"):
            self.assertIn(text, html)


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
