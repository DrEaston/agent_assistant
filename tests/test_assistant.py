"""The Assistant: to-dos, projects and reading, through Dieter's tools and the new pages."""

import secrets
import unittest
import uuid
import warnings
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

from apps.assistant import clock, connector, reading, routes
from core.connector.tools import ToolError
from database import reset_current_user_id, set_current_user_id

CHECKLIST = """Example output:

- [ ] Choo, Yangsze

  - ★ The Fox Wife
  - The Ghost Bride

- [ ] VanderMeer, Jeff

  - ★ Borne
  - Annihilation
"""


class ReadingParseTests(unittest.TestCase):
    def test_reads_a_written_bookstore_checklist(self):
        books = reading.parse_checklist(CHECKLIST)
        self.assertEqual([(b["author"], b["title"], b["high_priority"]) for b in books],
                         [("Choo, Yangsze", "The Fox Wife", True), ("Choo, Yangsze", "The Ghost Bride", False),
                          ("VanderMeer, Jeff", "Borne", True), ("VanderMeer, Jeff", "Annihilation", False)])
        self.assertEqual(reading.author_sort("Jeff VanderMeer"), "vandermeer, jeff")
        self.assertEqual(reading.author_sort("VanderMeer, Jeff"), "vandermeer, jeff")


class TypedTimeTests(unittest.TestCase):
    """Studio #112 (Dec 9): he typed 1:00 pm and it was saved as 1:00 pm UTC, 6:00 am for him."""

    def setUp(self):
        patch = mock.patch.dict("os.environ", {"APP_TIMEZONE": "America/Phoenix"})
        patch.start()
        self.addCleanup(patch.stop)

    def utc(self, stamp):
        return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M")

    def test_a_typed_time_is_his_time(self):
        self.assertEqual("2026-12-15 20:00", self.utc(clock.typed_timestamp("2026-12-15T13:00")))

    def test_next_weekday_is_always_ahead_and_within_a_week(self):
        def at(day, hour, minute=0):
            return datetime(2026, 12, day, hour, minute, tzinfo=clock.zone())
        for now, expected in ((at(9, 8), "2026-12-15 20:00"),       # Wednesday: next Tuesday
                              (at(15, 12, 59), "2026-12-15 20:00"),  # Tuesday, just before
                              (at(15, 13), "2026-12-22 20:00"),      # the reset itself: a week on
                              (at(14, 23), "2026-12-15 20:00")):     # late Monday, already Tuesday in UTC
            self.assertEqual(expected, self.utc(clock.next_weekday_timestamp("1", "13:00", now)))
        for day, time_text in (("7", "13:00"), ("x", "13:00"), ("1", "soon")):
            with self.assertRaises(ValueError):
                clock.next_weekday_timestamp(day, time_text)


class AssistantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.user_id = cls.db.create_user(f"assistant-{uuid.uuid4().hex[:8]}@example.com", "Assistant User", "x", "member")
        conn = cls.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (cls.user_id,))
        conn.commit()

    def setUp(self):
        self.token = set_current_user_id(self.user_id)
        self.client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.user_id, self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        self.client.cookies.set(self.api.SESSION_COOKIE_NAME, session)

    def tearDown(self):
        reset_current_user_id(self.token)

    def test_todos_with_dates(self):
        friday = (date.today() + timedelta(days=3)).isoformat()
        todo = connector.add_todo({"title": "Call the mechanic", "date": friday})
        self.assertEqual(todo["date"], friday)
        self.assertIn(todo["id"], [t["id"] for t in connector.list_todos({})["open"]])
        with self.assertRaises(ToolError):
            connector.add_todo({"title": "x", "date": "Friday"})
        moved = connector.update_todo({"todo_id": todo["id"], "date": ""})
        self.assertEqual(moved["date"], "")
        self.assertTrue(connector.complete_todo({"todo_id": todo["id"]})["done"])
        self.assertFalse(connector.complete_todo({"todo_id": todo["id"], "done": False})["done"])
        page = self.client.get("/apps/assistant").text
        self.assertIn("Call the mechanic", page)
        self.assertIn('action="/scheduler/create"', page)

    def test_rescheduling_todo_clears_its_old_due_notification(self):
        old_day = date.today().isoformat()
        future_day = (date.today() + timedelta(days=10)).isoformat()
        todo = connector.add_todo({"title": "Move this", "date": old_day})
        key = f"todo:{todo['id']}:{old_day}"
        self.api.notify_routes.store().post(self.user_id, "assistant", key, "Today: Move this", kind="todo")
        connector.update_todo({"todo_id": todo["id"], "date": future_day})
        self.assertEqual([], [item for item in self.api.notify_routes.store().posted(self.user_id)
                              if item["key"] == key])

    def test_studio_100_todo_tool_uses_arizona_date_after_utc_midnight(self):
        from unittest import mock
        from zoneinfo import ZoneInfo

        utc_time = datetime(2026, 12, 8, 1, 0, tzinfo=ZoneInfo("UTC"))
        with mock.patch.dict("os.environ", {"APP_TIMEZONE": "America/Phoenix"}), \
                mock.patch.object(clock, "datetime", wraps=datetime) as fake_datetime:
            fake_datetime.now.side_effect = lambda zone=None: utc_time.astimezone(zone) if zone else utc_time
            self.assertEqual(connector.list_todos({})["today"], "2026-12-07")

    def test_studio_095_todo_link_opens_work_and_drives_notifications(self):
        from unittest import mock

        today = self.api.app_today()
        todo = connector.add_todo({"title": "Label the run", "date": today.isoformat(),
                                   "url": "/apps/trainer/labels"})
        self.assertEqual(todo["url"], "/apps/trainer/labels")
        page = self.client.get("/apps/assistant").text
        self.assertIn('<a href="/apps/trainer/labels">Label the run</a>', page)
        with mock.patch.object(self.api.notify_routes.store(), "post") as post:
            self.api._tick_todos(self.user_id)
        matching = [call for call in post.call_args_list if call.args[2].startswith(f"todo:{todo['id']}:")]
        self.assertEqual(matching[0].kwargs["url"], "/apps/trainer/labels")
        overdue = self.api._notify_overdue_todos(self.user_id, False)
        self.assertNotIn("Label the run", [item["title"] for item in overdue])
        connector.update_todo({"todo_id": todo["id"], "date": (today - timedelta(days=1)).isoformat()})
        overdue = self.api._notify_overdue_todos(self.user_id, False)
        self.assertEqual(next(item["url"] for item in overdue if item["title"] == "Overdue: Label the run"),
                         "/apps/trainer/labels")
        with self.assertRaises(ToolError):
            connector.update_todo({"todo_id": todo["id"], "url": "javascript:alert(1)"})

    def test_studio_099_completing_and_reopening_todo_updates_its_notification(self):
        today = self.api.app_today()
        todo = connector.add_todo({"title": "Pick screenshots", "date": today.isoformat()})
        self.api._tick_todos(self.user_id)
        key = f"todo:{todo['id']}:{today.isoformat()}"
        store = self.api.notify_routes.store()
        self.assertIsNotNone(store.item(self.user_id, key))
        self.assertIn(f'action="/scheduler/{todo["id"]}/complete"', self.client.get("/").text)

        response = self.client.post(f"/scheduler/{todo['id']}/complete", data={"next": "/"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(store.item(self.user_id, key)["done_at"])
        connector.complete_todo({"todo_id": todo["id"], "done": False})
        self.assertIsNone(store.item(self.user_id, key)["done_at"])

    def test_optional_lesson_stays_open_in_academy_without_attention_or_push(self):
        day = self.api.app_today()
        lesson = connector.add_todo({"title": "Drawing tutorial", "date": day.isoformat(),
                                     "notes": "Self-paced Academy course", "url": "/projects/1"})
        required = connector.add_todo({"title": "Required safety lesson", "date": day.isoformat(),
                                       "url": "/academy/1"})
        self.assertIn("Today: Required safety lesson", self.client.get("/notifications").text)
        self.api._tick_todos(self.user_id)
        store = self.api.notify_routes.store()
        key = f"todo:{lesson['id']}:{day}"
        self.assertIsNone(store.item(self.user_id, key))
        store.post(self.user_id, "assistant", key, "Today: Drawing tutorial", kind="todo", push=True)
        self.assertNotIn(key, [i["key"] for i in store.to_push()])
        self.assertIn("Required safety lesson", self.client.get("/notifications").text)
        self.assertIn("Drawing tutorial", self.client.get("/academy").text)
        connector.update_todo({"todo_id": lesson["id"], "date": (day - timedelta(days=1)).isoformat()})
        for page in ("/", "/notifications"):
            self.assertNotIn("Drawing tutorial", self.client.get(page).text.split(">Lately<")[0])
        result = connector.list_todos({})
        self.assertIn(lesson["id"], [i["id"] for i in result["open"]])
        self.assertFalse(any("Drawing tutorial" in i["title"] for i in result["waiting_on_him"]))
        connector.complete_todo({"todo_id": required["id"]})
        connector.complete_todo({"todo_id": lesson["id"]})

    def test_projects_through_tools_and_pages(self):
        self.name = f"Garden shed {uuid.uuid4().hex[:6]}"
        project_id = self.db.add_project(self.name, "Build a small shed.")
        self.assertIn(self.name, [p["name"] for p in connector.list_projects({})["projects"]])
        action = connector.add_action({"project_id": project_id, "action": "Buy lumber", "priority": "high"})
        connector.add_note({"project_id": project_id, "note": "8x6 footprint"})
        seen = connector.get_project({"project_id": project_id})
        self.assertEqual(seen["project_number"], f"P{project_id}")
        self.assertEqual([a["action"] for a in seen["actions"]], ["Buy lumber"])
        self.assertEqual(seen["recent_notes"][0]["note"], "8x6 footprint")
        page = self.client.get(f"/projects/{project_id}").text
        self.assertIn(f"P{project_id}", page)
        self.assertIn("Garden shed", page)
        self.assertIn("8x6 footprint", page)
        self.assertIn(f'href="/projects/{project_id}/actions/{action["id"]}"', page)
        self.assertTrue(connector.complete_action({"action_id": action["id"]})["done"])
        self.assertTrue(connector.get_project({"project_id": project_id})["actions"][0]["done"])
        self.assertIn("Done (1)", self.client.get(f"/projects/{project_id}").text)
        self.assertEqual(self.client.get(f"/projects/{project_id}/actions/{action['id']}").status_code, 200)
        projects_page = self.client.get("/apps/assistant/projects").text
        self.assertIn("Garden shed", projects_page)
        self.assertIn(f"P{project_id}", projects_page)
        self.assertIn("Business/Career", projects_page)
        search = connector.search_projects({"query": f"p{project_id}"})
        self.assertEqual(search["projects"][0]["id"], project_id)
        self.assertEqual(search["projects"][0]["matched_in"], ["project number"])
        search = connector.search_projects({"query": "8x6 footprint"})
        self.assertEqual(search["projects"][0]["matched_in"], ["notes"])
        self.client.post(f"/projects/{project_id}/update", data={"name": self.name,
                         "description": "Build a small shed.", "priority_score": 3, "category": "Personal"})
        self.assertEqual(connector.get_project({"project_id": project_id})["category"], "Personal")

    def test_projects_page_groups_suggests_and_changes_category(self):
        lab = self.db.add_project(f"Lab {uuid.uuid4().hex[:6]}", "Local AI laboratory - GPU workstation acquisition")
        plain = self.db.add_project(f"Shed {uuid.uuid4().hex[:6]}", "Build a shed")
        from apps.assistant import projects as ph
        self.assertEqual(ph.suggested_category("Other", "x", "GPU workstation"), "Hardware & Lab")
        self.assertEqual(ph.suggested_category("Personal", "x", "GPU workstation"), "Personal")
        self.assertEqual(ph.suggested_category("Other", "Shed", "Build a shed"), "Other")
        rows = {r["id"]: r for r in routes.assistant_project_rows()}
        self.assertEqual(rows[lab]["category"], "Hardware & Lab")
        self.assertEqual(rows[plain]["category"], "Other")
        self.assertIn("Hardware &amp; Lab", self.client.get("/apps/assistant/projects").text)
        r = self.client.post(f"/projects/{plain}/category", data={"category": "Research"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(connector.get_project({"project_id": plain})["category"], "Research")
        self.client.post(f"/projects/{lab}/category", data={"category": "Personal"})
        rows = {r["id"]: r for r in routes.assistant_project_rows()}
        self.assertEqual(rows[lab]["category"], "Personal")

    def test_project_search_labels_inactive_exact_matches(self):
        project_id = self.db.add_project(f"Finished project {uuid.uuid4().hex[:6]}", "Old result")
        self.db.update_project_status(project_id, "archived")
        self.assertFalse(any(p["id"] == project_id for p in connector.search_projects({"query": "Old result"})["projects"]))
        exact = connector.search_projects({"query": str(project_id)})["projects"]
        self.assertEqual(exact[0]["status"], "archived")

    def test_projects_can_be_started_and_planned_through_tools(self):
        name = f"Residency prep {uuid.uuid4().hex[:6]}"
        made = connector.create_project({"name": name, "description": "Roadmap v1", "kind": "research"})
        with self.assertRaises(ToolError):
            connector.create_project({"name": name.upper()})  # one project per name
        connector.update_project({"project_id": made["id"], "description": "Roadmap v2"})
        action = connector.add_action({"project_id": made["id"], "action": "Let ChatGPT connect"})
        connector.add_action_step({"action_id": action["id"], "step": "Allow ChatGPT's sign-in address"})
        seen = connector.get_project({"project_id": made["id"]})
        self.assertEqual(seen["description"], "Roadmap v2")
        self.assertEqual(seen["actions"][0]["steps"][0]["step"], "Allow ChatGPT's sign-in address")
        with self.assertRaises(ToolError):
            connector.update_project({"project_id": made["id"]})
        with self.assertRaises(ToolError):
            connector.add_action_step({"action_id": 99999999, "step": "x"})

    def test_suggestions_wait_for_his_ok_and_skips_are_remembered(self):
        tag = uuid.uuid4().hex[:6]
        connector.add_book({"title": f"Shelf Book {tag}", "author": "Writer, Some"})
        made = connector.suggest_books({"asked_for": "something strange", "assistant": "claude", "books": [
            {"title": f"Keep Me {tag}", "author": "Ann Author", "reason": "Dreamlike, like the ones he rated highly."},
            {"title": f"Skip Me {tag}", "author": "Bo Writer", "reason": "Short."},
            {"title": f"Shelf Book {tag}", "author": "Writer, Some", "reason": "Already there."}]})
        self.assertEqual([b["title"] for b in made["added"]], [f"Keep Me {tag}", f"Skip Me {tag}"])
        self.assertIn("already on his shelf", made["skipped"][0]["why"])
        page = self.client.get("/apps/assistant/reading").text
        self.assertIn("Suggestions waiting for your OK", page)
        self.assertIn("Dreamlike, like the ones he rated highly.", page)
        ids = {s["title"]: s["id"] for s in reading.ReadingStore(self.db).suggestions()}
        self.client.post(f"/apps/assistant/reading/suggestions/{ids[f'Keep Me {tag}']}", data={"decision": "keep_star"})
        self.client.post(f"/apps/assistant/reading/suggestions/{ids[f'Skip Me {tag}']}", data={"decision": "skip"})
        books = {b["title"]: b for b in reading.ReadingStore(self.db).books()}
        self.assertEqual((books[f"Keep Me {tag}"]["status"], books[f"Keep Me {tag}"]["high_priority"]), ("want", 1))
        self.assertEqual(books[f"Skip Me {tag}"]["status"], "not_for_me")
        self.assertNotIn(f"Skip Me {tag}", self.client.get("/apps/assistant/reading").text)  # hidden from the shelf
        again = connector.suggest_books({"asked_for": "x", "assistant": "chatgpt",
                                         "books": [{"title": f"Skip Me {tag}", "author": "Bo Writer", "reason": "r"}]})
        self.assertEqual(again["added"], [])  # never suggested again
        self.assertIn(f"Skip Me {tag}", [b["title"] for b in connector.reading_taste({})["not_for_me"]])

    def test_ratings_and_thoughts_once_read(self):
        book = connector.add_book({"title": f"Rated {uuid.uuid4().hex[:6]}", "author": "Choo, Yangsze"})
        connector.update_book({"book_id": book["id"], "status": "read", "rating": 5, "thoughts": "Loved the foxes."})
        taste = connector.reading_taste({})
        self.assertIn({"title": book["title"], "author": "Choo, Yangsze", "rating": 5, "thoughts": "Loved the foxes."},
                      taste["rated"])
        self.assertIn("Choo, Yangsze", taste["loved_authors"])
        self.client.post(f"/apps/assistant/reading/{book['id']}/rate", data={"rating": "4", "thoughts": "Still good."})
        self.assertEqual(reading.ReadingStore(self.db).book(book["id"])["rating"], 4)
        with self.assertRaises(ToolError):
            connector.update_book({"book_id": book["id"], "rating": 9})

    def test_studio_035_reading_and_the_bookstore(self):
        book = connector.add_book({"title": "Piranesi", "author": "Susanna Clarke", "high_priority": True})
        connector.add_book({"title": "Jonathan Strange", "author": "Clarke, Susanna"})
        listing = connector.reading_list({"bookstore": True})
        clarke = next(g for g in listing["bookstore_checklist"] if "Clarke" in g["author"])
        self.assertEqual(clarke["books"][0], "★ Piranesi")  # one shelf for both spellings of her name
        connector.check_shelf({"author": "clarke"})
        self.assertTrue(next(g for g in reading.ReadingStore(self.db).checklist() if g["key"] == clarke["shelf_key"])["checked"])
        found = connector.update_book({"title": "piranesi", "status": "found"})
        self.assertEqual(found["status"], "found")
        self.assertEqual(found["id"], book["id"])
        connector.check_shelf({"finish_visit": True})
        self.assertFalse(any(g["checked"] for g in reading.ReadingStore(self.db).checklist()))
        page = self.client.get("/apps/assistant/reading").text
        self.assertIn("★ </span>Piranesi", page)
        self.assertIn("Jonathan Strange", self.client.get("/apps/assistant/reading/bookstore").text)
        r = self.client.post(f"/apps/assistant/reading/{book['id']}/status", data={"status": "read"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(reading.ReadingStore(self.db).book(book["id"])["status"], "read")

    def test_studio_075_old_assistant_addresses_go_to_the_new_pages(self):
        for old, new in (("/apps/assistant/planner", "/apps/assistant"), ("/apps/assistant/scheduler", "/apps/assistant"),
                         ("/projects", "/apps/assistant/projects")):
            r = self.client.get(old, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (303, new))

    def test_dieter_chat_answers_on_assistant_pages_and_today(self):
        from unittest import mock
        with mock.patch.object(self.api.claude_agent, "available", return_value=True):
            for path, text in (("/apps/assistant", "add milk"), ("/projects/3", "note this"), ("/", "remind me to call mom")):
                self.assertTrue(self.api.dieter_chat_handles(self.api.DieterActionMessage(content=text, page_url=path)), path)
        names = {s["name"] for s in self.api.ASSISTANT_TOOLS.list()}
        self.assertTrue({"assistant_add_todo", "assistant_reading_list", "assistant_check_shelf"} <= names)


if __name__ == "__main__":
    unittest.main()
