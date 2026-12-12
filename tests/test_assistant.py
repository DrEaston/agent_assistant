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

    def test_usage_page_records_verified_readings_and_keeps_users_separate(self):
        self.db.connect().execute("DELETE FROM usage_snapshots WHERE user_id = ?", [self.user_id])
        self.db._commit()
        page = self.client.get("/apps/assistant/usage")
        self.assertEqual(200, page.status_code)
        self.assertIn("No current readings.", page.text)
        response = self.client.post("/apps/assistant/usage/snapshot", data={
            "period_kind": "rolling", "product_pool": "Shared agent pool",
            "remaining_percent": "42.5", "reset_at": "", "availability": "current",
        }, follow_redirects=False)
        self.assertEqual(303, response.status_code)
        page = self.client.get("/apps/assistant/usage").text
        self.assertIn("42.5% left", page)
        self.assertIn("Codex · 5-hour", page)

        other = self.db.create_user(f"usage-{uuid.uuid4().hex[:8]}@example.com", "Other", "x", "member")
        token = set_current_user_id(other)
        try:
            self.assertEqual([], routes.usage_monitor().current(other, "openai"))
        finally:
            reset_current_user_id(token)

    def test_usage_form_validates_and_saves_warning_choices(self):
        bad = self.client.post("/apps/assistant/usage/snapshot", data={
            "period_kind": "rolling", "product_pool": "Shared pool",
            "remaining_percent": "101", "availability": "current",
        })
        self.assertEqual(400, bad.status_code)
        response = self.client.post("/apps/assistant/usage/warnings", data={
            "period_kind": "weekly", "threshold_50": "on", "threshold_10": "on",
        }, follow_redirects=False)
        self.assertEqual(303, response.status_code)
        saved = routes.usage_monitor().store.warning_settings(self.user_id, "openai")
        self.assertEqual(True, saved[("weekly", 50)])
        self.assertEqual(False, saved[("weekly", 25)])

    def test_quick_reading_saves_what_claude_pacing_reads(self):
        """Studio #112: the % he's used this week and when it resets, instead of nine fields."""
        from core.chat.builds import Builds

        page = self.client.get("/apps/assistant/usage").text
        self.assertNotIn('action="/apps/assistant/usage/quick"', page)
        reset = datetime.now(clock.zone()) + timedelta(days=6)
        response = self.client.post("/apps/assistant/usage/quick", data={
            "provider": "anthropic", "used_percent": "90", "reset_day": str(reset.weekday()),
            "reset_time": reset.strftime("%H:%M"),
        }, follow_redirects=False)
        self.assertEqual(303, response.status_code)
        rows = routes.usage_monitor().current(self.user_id, "anthropic")
        weekly = [r for r in rows if r["product"] == "claude_code" and r["period_kind"] == "weekly"]
        self.assertEqual(1, len(weekly))
        self.assertEqual("allowance", weekly[0]["usage_kind"])
        self.assertEqual("Claude Code", weekly[0]["product_pool"])
        self.assertEqual(10, weekly[0]["remaining_percent"])
        # 10% left with ~6 of 7 days to go is ahead of pace, so Claude's pacing now holds builds back.
        self.assertFalse(Builds(self.db, None).claude_on_weekly_pace(self.user_id))

        response = self.client.post("/apps/assistant/usage/quick", data={
            "provider": "openai", "used_percent": "36", "reset_day": "", "reset_time": "",
        }, follow_redirects=False)
        self.assertEqual(303, response.status_code)
        codex = routes.usage_monitor().current(self.user_id, "openai")
        self.assertTrue(any(r["product"] == "shared_agent_pool" and r["period_kind"] == "weekly"
                            and r["product_pool"] == "Codex shared pool" for r in codex))

        self.assertEqual(400, self.client.post("/apps/assistant/usage/quick", data={
            "provider": "google", "used_percent": "50"}).status_code)
        self.assertEqual(400, self.client.post("/apps/assistant/usage/quick", data={
            "provider": "anthropic", "used_percent": "120"}).status_code)
        self.assertEqual(400, self.client.post("/apps/assistant/usage/quick", data={
            "provider": "anthropic", "used_percent": "20", "reset_day": "1"}).status_code)

    def test_quick_reading_starts_on_tuesday_then_remembers_his_reset(self):
        """Studio #112 (Dec 9): the reset is a weekday and a time, his time; a wrong-zone old reading isn't copied."""
        user = self.db.create_user(f"quick-{uuid.uuid4().hex[:8]}@example.com", "Quick", "x", "member")
        token = set_current_user_id(user)
        try:
            monitor = routes.usage_monitor()
            self.assertEqual({"reset_day": 1, "reset_time": "13:00"},
                             routes._quick_reset(monitor, user, "anthropic"))
            self.assertEqual({"reset_day": "", "reset_time": ""}, routes._quick_reset(monitor, user, "openai"))
            old = {"provider": "anthropic", "source_kind": "manual_web", "product": "claude_code",
                   "usage_kind": "allowance", "product_pool": "Claude Code", "period_kind": "weekly",
                   "remaining_percent": 75, "reset_at": clock.next_weekday_timestamp(1, "06:00")}
            monitor.record_snapshot(user, old)
            self.assertEqual("13:00", routes._quick_reset(monitor, user, "anthropic")["reset_time"])
            routes.assistant_usage_quick("anthropic", used_percent="25", reset_day="3", reset_time="09:30")
            self.assertEqual({"reset_day": 3, "reset_time": "09:30"},
                             routes._quick_reset(monitor, user, "anthropic"))
            saved = monitor.current(user, "anthropic")[0]
            self.assertEqual(75, saved["remaining_percent"])
            self.assertIn("9:30 AM", routes._usage_view(saved)["reset_label"])
        finally:
            reset_current_user_id(token)

    def test_studio_105_usage_page_groups_providers_and_accepts_claude_readings(self):
        response = self.client.post("/apps/assistant/usage/snapshot", data={
            "provider": "anthropic", "product": "claude_code", "usage_kind": "allowance",
            "period_kind": "weekly", "product_pool": "Claude Code", "remaining_percent": "55",
            "availability": "current",
        }, follow_redirects=False)
        self.assertEqual(303, response.status_code)
        page = self.client.get("/apps/assistant/usage").text
        self.assertIn("Claude plan", page)
        self.assertIn("55.0% left", page)
        self.assertNotIn("Claude Code <code>/status</code>", page)
        self.assertNotIn("Gemini", page)
        self.assertNotIn(">0% remaining<", page)

    def test_studio_155_usage_page_has_one_card_per_provider_and_explicit_missing_state(self):
        # Studio #155: missing readings are explicit without inventing a zero.
        page = self.client.get("/apps/assistant/usage").text
        self.assertIn("No current reading:", page)

    def test_studio_155_usage_view_formats_reset_countdown_and_pacing(self):
        row = {"observed_at": 2_000_000_000, "age_seconds": 60, "reset_at": 2_000_302_400,
               "reset_seconds": 302_400, "payload": {"source_kind": "codex_session_log"},
               "pace": {"consumed_percent": 40, "elapsed_percent": 50, "difference": -10}}
        view = routes._usage_view(row)
        self.assertEqual("in 3 days 12 h", view["reset_countdown"])
        self.assertEqual("10 points under elapsed pace", view["pace_label"])

    def test_studio_158_duet_reports_credit_through_connector_and_gets_its_own_card(self):
        names = {tool["name"] for tool in connector.tools().list()}
        self.assertIn("assistant_report_usage_snapshot", names)
        saved = connector.report_usage_snapshot({
            "provider": "anthropic", "product": "claude_duet", "usage_kind": "credit_spend",
            "product_pool": "Claude Duet credit", "period_kind": "credits",
            "spend_amount": 2, "currency": "USD", "reset_at": datetime.now().timestamp() + 86400,
        })
        self.assertTrue(saved["saved"])
        page = self.client.get("/apps/assistant/usage").text
        self.assertIn("<strong>Claude Duet credit · Credits</strong>", page)
        self.assertIn("USD 2.0 used", page)
        self.assertIn("Credit ends", page)
        self.assertNotIn("Reported by connected agent", page)

    def test_studio_178_usage_page_shows_only_current_shared_allowances(self):
        self.db.connect().execute("DELETE FROM usage_snapshots WHERE user_id = ?", [self.user_id])
        self.db._commit()
        monitor = routes.usage_monitor()
        now = datetime.now().timestamp()
        common = {"provider": "anthropic", "source_kind": "connector_agent",
                  "usage_kind": "allowance", "period_kind": "weekly",
                  "reset_at": now + 3 * 86400}
        monitor.record_snapshot(self.user_id, dict(common, product="claude_chat",
                                                   product_pool="Claude chat", remaining_percent=42,
                                                   observed_at=now - 120))
        monitor.record_snapshot(self.user_id, dict(common, product="claude_code",
                                                   product_pool="Claude Code", remaining_percent=39,
                                                   observed_at=now - 60))
        monitor.record_snapshot(self.user_id, {
            "provider": "openai", "source_kind": "connector_agent", "product": "shared_agent_pool",
            "usage_kind": "allowance", "product_pool": "old Codex window", "period_kind": "weekly",
            "remaining_percent": 93, "observed_at": now - 3 * 86400,
        })

        page = self.client.get("/apps/assistant/usage").text
        self.assertIn("Claude plan · Weekly", page)
        self.assertIn("39.0% left", page)
        self.assertNotIn("42.0% left", page)
        self.assertNotIn("93.0% left", page)
        self.assertNotIn("Quick reading", page)
        self.assertNotIn("Recent readings", page)
        self.assertNotIn("Report from this PC", page)
        usage_content = page.split('<main class="wrap stack">', 1)[1].split("</main>", 1)[0]
        self.assertNotIn("<form", usage_content)

    def test_studio_183_duet_shows_weekly_reset_separate_from_credit_end(self):
        """Studio #183: the weekly renewal rolls forward without replacing the credit end."""
        monitor = routes.usage_monitor()
        now = datetime.now(clock.zone()).timestamp()
        weekly_reset = now - 60
        credit_end = now + 20 * 86400
        saved = monitor.record_snapshot(self.user_id, {
            "provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
            "usage_kind": "credit_spend", "product_pool": "Claude Duet credit",
            "period_kind": "credits", "spend_amount": 12, "currency": "USD",
            "reset_at": credit_end, "weekly_reset_at": weekly_reset,
        })
        self.assertEqual(weekly_reset, saved["weekly_reset_at"])
        self.assertEqual(credit_end, saved["reset_at"])

        page = self.client.get("/apps/assistant/usage").text
        next_weekly = routes._usage_view({"observed_at": now, "age_seconds": 0,
                                          "weekly_reset_at": weekly_reset + 7 * 86400})
        credit = routes._usage_view({"observed_at": now, "age_seconds": 0,
                                     "reset_at": credit_end})
        self.assertIn(f"Weekly reset {next_weekly['weekly_reset_label']}", page)
        self.assertIn(f"Credit ends {credit['reset_label']}", page)
        tool = next(item for item in connector.tools().list()
                    if item["name"] == "assistant_report_usage_snapshot")
        self.assertIn("weekly_reset_at", tool["inputSchema"]["properties"])

    def test_usage_device_endpoint_authenticates_validates_and_rate_limits(self):
        device_user = self.db.create_user(f"device-{uuid.uuid4().hex[:8]}@example.com", "Device User", "x", "member")
        user_context = set_current_user_id(device_user)
        try:
            token = routes.repo_store().create_token("Usage helper")
            another = routes.repo_store().create_token("Other helper")
        finally:
            reset_current_user_id(user_context)
        self.client.cookies.clear()
        reading = {"provider": "openai", "source_kind": "manual_cli", "product_pool": "Shared agent pool",
                   "period_kind": "weekly", "remaining_percent": 64}
        self.assertEqual(401, self.client.post("/api/usage/snapshots", json=reading).status_code)
        headers = {"Authorization": f"Bearer {token}"}
        saved = self.client.post("/api/usage/snapshots", json=reading, headers=headers)
        self.assertEqual(200, saved.status_code)
        self.assertTrue(saved.json()["saved"])
        self.assertEqual(429, self.client.post("/api/usage/snapshots", json=reading, headers=headers).status_code)

        bad = dict(reading, remaining_percent=101)
        self.assertEqual(400, self.client.post("/api/usage/snapshots", json=bad,
                                               headers={"Authorization": f"Bearer {another}"}).status_code)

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

    def test_projects_through_tools_and_pages(self):
        self.name = f"Garden shed {uuid.uuid4().hex[:6]}"
        project_id = self.db.add_project(self.name, "Build a small shed.")
        self.assertIn(self.name, [p["name"] for p in connector.list_projects({})["projects"]])
        action = connector.add_action({"project_id": project_id, "action": "Buy lumber", "priority": "high"})
        connector.add_note({"project_id": project_id, "note": "8x6 footprint"})
        seen = connector.get_project({"project_id": project_id})
        self.assertEqual([a["action"] for a in seen["actions"]], ["Buy lumber"])
        self.assertEqual(seen["recent_notes"][0]["note"], "8x6 footprint")
        page = self.client.get(f"/projects/{project_id}").text
        self.assertIn("Garden shed", page)
        self.assertIn("8x6 footprint", page)
        self.assertIn(f'href="/projects/{project_id}/actions/{action["id"]}"', page)
        self.assertTrue(connector.complete_action({"action_id": action["id"]})["done"])
        self.assertTrue(connector.get_project({"project_id": project_id})["actions"][0]["done"])
        self.assertIn("Done (1)", self.client.get(f"/projects/{project_id}").text)
        self.assertEqual(self.client.get(f"/projects/{project_id}/actions/{action['id']}").status_code, 200)
        self.assertIn("Garden shed", self.client.get("/apps/assistant/projects").text)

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
