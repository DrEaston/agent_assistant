"""Dieter Studio: an inbox of problem reports that Claude reads and closes through the connector."""

import json
import tempfile
import time
import unittest
import warnings
from unittest import mock
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import connector, routes
from apps.issues.store import StudioStore
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None,
                         summarize=lambda text, page_url="", page_title="": {"title": "Drafted title", "area": "Kitchen / Recipes"},
                         areas=("Kitchen / Recipes", "Trainer"))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add_report(self, text="The timer didn't ring.", **fields):
        return self.db.add_app_feedback_report(title=fields.get("title", "Timer"), area="Kitchen / Recipes",
                                               page_url="/apps/recipes", page_title="Kitchen", reporter_name="Curtis",
                                               reporter_email="", raw_feedback=text)

    def test_old_codex_runs_are_copied_onto_their_report_once(self):
        report_id = self.add_report()
        conn = self.db.connect()
        for status, note in (("failed", "Codex not found"), ("ready_for_testing", "Added the timer chime.")):
            conn.execute("INSERT INTO app_feedback_codex_runs (report_id, status, plan, result_note) VALUES (?, ?, 'plan', ?)",
                         (report_id, status, note))
        conn.commit()
        store = StudioStore(self.db)
        self.assertEqual(store.archive_codex_runs(), 1)
        self.assertEqual(store.archive_codex_runs(), 0)
        history = store.report(report_id)["codex_history"]
        self.assertEqual([r["status"] for r in history], ["failed", "ready_for_testing"])
        page = self.client.get(f"/apps/issues/{report_id}")
        self.assertIn("Earlier Codex attempts (2)", page.text)
        self.assertIn("Added the timer chime.", page.text)

    def test_several_pictures_are_kept_on_the_report_in_order(self):
        files = [("pictures", (f"shot{n}.png", b"png%d" % n, "image/png")) for n in range(1, 7)]
        r = self.client.post("/apps/issues/create", data={"text": "Trainer home looks off"}, files=files,
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        report_id = int(r.headers["location"].rsplit("/", 1)[1])
        pics = StudioStore(self.db).pictures(report_id)
        self.assertEqual([p["filename"] for p in pics], [f"shot{n}.png" for n in range(1, 7)])
        page = self.client.get(f"/apps/issues/{report_id}")
        self.assertEqual(page.text.count(f"/apps/issues/{report_id}/pictures/"), 12)
        got = self.client.get(f"/apps/issues/{report_id}/pictures/{pics[2]['id']}")
        self.assertEqual((got.content, got.headers["content-type"]), (b"png3", "image/png"))
        self.assertIn("shot1.png, shot2.png", routes._report_message(StudioStore(self.db).report(report_id)))

    def test_no_picture_and_too_many_pictures(self):
        r = self.client.post("/apps/issues/create", data={"text": "No pictures"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        files = [("pictures", (f"s{n}.png", b"x", "image/png")) for n in range(11)]
        r = self.client.post("/apps/issues/create", data={"text": "Too many"}, files=files)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.db.connect().execute("SELECT id FROM app_feedback_reports").fetchall()), 1)

    def test_heartbeat_table_is_gone(self):
        row = self.db.connect().execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'app_feedback_codex_worker_heartbeats'").fetchone()
        self.assertIsNone(row)

    def test_inbox_create_status_and_delete(self):
        r = self.client.post("/apps/issues/create", data={"text": "Make the grocery list bigger", "page": "/apps/recipes"},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        report_id = int(r.headers["location"].rsplit("/", 1)[-1])
        report = StudioStore(self.db).report(report_id)
        self.assertEqual((report["title"], report["area"]), ("Drafted title", "Kitchen / Recipes"))
        self.assertIn("Drafted title", self.client.get("/apps/issues").text)
        self.assertIn('href="/apps/issues/now">Now</a>', self.client.get("/apps/issues").text)
        page = self.client.get(f"/apps/issues/{report_id}")
        self.assertIn("Studio reports", page.text)  # how to ask Claude about it
        self.assertNotIn("/send", page.text)
        self.client.post(f"/apps/issues/{report_id}/status", data={"status": "done"})
        self.assertEqual(StudioStore(self.db).report(report_id)["status"], "done")
        self.assertIn("Drafted title", self.client.get("/apps/issues?show=done").text)
        self.assertEqual(self.client.post(f"/apps/issues/{report_id}/status", data={"status": "bogus"}).status_code, 400)
        self.assertEqual(self.client.post(f"/apps/issues/{report_id}/delete").status_code, 400)  # needs the typed word
        self.assertIsNotNone(StudioStore(self.db).report(report_id))
        self.client.post(f"/apps/issues/{report_id}/delete", data={"confirm": "delete"})
        self.assertIsNone(StudioStore(self.db).report(report_id))
        # soft delete: the row is still there, listed under Deleted, and can be restored
        self.assertEqual(len(self.db.connect().execute("SELECT id FROM app_feedback_reports").fetchall()), 1)
        self.assertIn("Drafted title", self.client.get("/apps/issues?show=deleted").text)
        self.assertNotIn("Drafted title", self.client.get("/apps/issues?show=done").text)
        self.client.post(f"/apps/issues/{report_id}/restore")
        self.assertIsNotNone(StudioStore(self.db).report(report_id))

    def test_studio_094_now_navigation_and_retired_route(self):
        """Studio exposes Now and redirects the retired Assistant address."""
        from apps.assistant.routes import assistant_now_moved

        self.assertIn('href="/apps/issues/now">Now</a>', self.client.get("/apps/issues").text)
        response = assistant_now_moved()
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/apps/issues/now")

    def test_phone_review_is_private_resumable_and_completes(self):
        review_id = routes.review_store().put(7, "studio", "60", "Check test answers", [
            {"prompt": "Which tool should answer this?", "proposed": "search"},
            {"prompt": "Keep this route?", "proposed": {"tool": "files"}},
        ])
        with mock.patch.object(routes, "_user_id", return_value=8):
            self.assertEqual(self.client.get(f"/reviews/{review_id}").status_code, 404)
        with mock.patch.object(routes, "_user_id", return_value=7):
            page = self.client.get(f"/reviews/{review_id}")
            self.assertEqual(page.status_code, 200)
            self.assertIn("0 of 2 checked", page.text)
            self.assertIn("Keep", page.text)
            first = routes.review_store().get(review_id, 7)["items"][0]
            response = self.client.post(f"/reviews/{review_id}/items/{first['id']}",
                                        data={"decision": "keep"}, follow_redirects=True)
            self.assertIn("1 of 2 checked", response.text)
            second = routes.review_store().get(review_id, 7)["items"][1]
            response = self.client.post(f"/reviews/{review_id}/items/{second['id']}",
                                        data={"decision": "change", "changed": "calendar"},
                                        follow_redirects=True)
            self.assertIn("All 2 checked", response.text)

    def test_connector_review_round_trip_returns_phone_destination(self):
        report_id = self.add_report()
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            created = connector.put_review({"report_id": report_id, "title": "Check answers", "items": [
                {"prompt": "Use search?", "proposed": "search"},
            ]})
            self.assertEqual(created["destination_url"], f"/reviews/{created['review_id']}")
            item = routes.review_store().get(created["review_id"], admin)["items"][0]
            routes.review_store().decide(created["review_id"], admin, item["id"], "change", "files")
            result = connector.get_review({"review_id": created["review_id"]})
            self.assertTrue(result["complete"])
            self.assertEqual(result["items"][0]["changed"], "files")
        finally:
            reset_current_user_id(token)

    def test_old_github_link_still_shows(self):
        report_id = self.add_report()
        conn = self.db.connect()
        conn.execute("UPDATE app_feedback_reports SET github_issue_url = ?, status = 'sent' WHERE id = ?",
                     ("https://github.com/DrEaston/agent_assistant/issues/9", report_id))
        conn.commit()
        page = self.client.get(f"/apps/issues/{report_id}").text
        self.assertIn("Old GitHub issue", page)
        self.assertIn("With Claude", page)

    def test_claude_reads_and_closes_reports_as_admin_only(self):
        report_id = self.add_report()
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            listed = connector.list_reports({})["reports"]
            self.assertEqual([(r["id"], r["title"], r["page"]) for r in listed], [(report_id, "Timer", "/apps/recipes")])
            report = connector.get_report({"report_id": report_id})
            self.assertEqual(report["text"], "The timer didn't ring.")
            noted = connector.set_status({"report_id": report_id, "note": "Looking into it."})
            self.assertEqual(noted["status"], "New")  # a note alone keeps the status
            self.assertEqual(StudioStore(self.db).report(report_id)["history"][-1]["summary"], "Looking into it.")
            with self.assertRaises(ToolError):
                connector.set_status({"report_id": report_id})
            done = connector.set_status({"report_id": report_id, "status": "done", "note": "Timer chimes now."})
            self.assertEqual(done["status"], "Done")
            self.assertEqual(connector.list_reports({})["reports"], [])
            self.assertEqual(StudioStore(self.db).report(report_id)["history"][-1]["summary"], "Timer chimes now.")
            with self.assertRaises(ToolError):
                connector.set_status({"report_id": report_id, "status": "sent"})
            with self.assertRaises(ToolError):
                connector.get_report({"report_id": 9999})
        finally:
            reset_current_user_id(token)
        member = self.db.create_user("guest@example.com", "Guest", "x", "member")
        token = set_current_user_id(member)
        try:
            with self.assertRaises(ToolError):
                connector.list_reports({})
        finally:
            reset_current_user_id(token)

    def test_studio_424_admin_can_reserve_and_clear_duet_lane(self):
        report_id = self.add_report()
        tools = connector.tools()
        name = "studio_set_lane"
        schema = tools.tools[name].schema()["inputSchema"]
        self.assertCountEqual(schema["required"], ["report_id", "lane"])
        self.assertCountEqual(schema["properties"]["lane"]["enum"], ["", "claude_duet", "deepseek"])
        admin = self.db.create_user("admin@example.com", "Admin", "x", "admin")
        token = set_current_user_id(admin)
        try:
            result = tools.call(name, {"report_id": report_id, "lane": "claude_duet"})
            self.assertEqual((result["id"], result["title"], result["builder_lane"]),
                             (report_id, "Timer", "claude_duet"))
            self.assertEqual(routes.store().builder_lane(report_id), "claude_duet")
            for args in ({"lane": "codex"}, {"lane": "unknown"}, {"lane": None}, {}):
                with self.subTest(args=args), self.assertRaises(ToolError):
                    tools.call(name, {"report_id": report_id, **args})
            self.assertEqual(routes.store().builder_lane(report_id), "claude_duet")
            trial = tools.call(name, {"report_id": report_id, "lane": "deepseek"})
            self.assertEqual(trial["builder_lane"], "deepseek")
            cleared = tools.call(name, {"report_id": report_id, "lane": ""})
            self.assertEqual(cleared["builder_lane"], "")
            self.assertEqual(routes.store().builder_lane(report_id), "")
            with self.assertRaises(ToolError):
                tools.call(name, {"report_id": 9999, "lane": "claude_duet"})
        finally:
            reset_current_user_id(token)

        member = self.db.create_user("guest@example.com", "Guest", "x", "member")
        token = set_current_user_id(member)
        try:
            with self.assertRaisesRegex(ToolError, "admin"):
                tools.call(name, {"report_id": report_id, "lane": "claude_duet"})
            self.assertEqual(routes.store().builder_lane(report_id), "")
        finally:
            reset_current_user_id(token)

    def test_chatgpt_sends_a_build_request_to_studio(self):
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            sent = connector.request_change({
                "title": "Store ChatGPT images", "what": "Keep the Ragnar picture with the table it came from.",
                "done_when": "The Ragnar table page shows the picture.", "details": "fileParams: image",
                "area": "Logbook", "assistant": "chatgpt"})
            report = connector.get_report({"report_id": sent["report_id"]})
            self.assertEqual(report["title"], "[ChatGPT] Store ChatGPT images")
            self.assertEqual(report["area"], "Logbook")
            self.assertEqual(report["reporter"], "ChatGPT (for Curtis)")
            for bit in ("Sent by ChatGPT for Curtis.", "## What he wants", "Ragnar picture",
                        "## How he'll know it works", "## Details", "fileParams"):
                self.assertIn(bit, report["text"])
            self.assertIn(sent["report_id"], [r["id"] for r in connector.list_reports({})["reports"]])
            for missing in ({"what": "x", "done_when": "y", "assistant": "chatgpt"},
                            {"title": "x", "what": "x", "done_when": "y", "assistant": "someone"},
                            {"title": "x", "what": "x", "assistant": "chatgpt"}):
                with self.assertRaises(ToolError):
                    connector.request_change(missing)
        finally:
            reset_current_user_id(token)
        member = self.db.create_user("member@example.com", "Member", "x", "member")
        token = set_current_user_id(member)
        try:
            with self.assertRaises(ToolError):
                connector.request_change({"title": "x", "what": "x", "done_when": "y", "assistant": "chatgpt"})
        finally:
            reset_current_user_id(token)

    def test_studio_088_finished_reports_do_not_stay_in_progress(self):
        fixed, old, fresh = self.add_report(), self.add_report(title="Old"), self.add_report(title="Fresh")
        conn = self.db.connect()
        conn.execute("UPDATE app_feedback_reports SET created_at = '2026-11-01 10:00:00', updated_at = '2026-11-01 10:00:00' "
                     "WHERE id = ?", (old,))
        conn.commit()
        store = StudioStore(self.db)
        store.set_status(fixed, "ready_for_review", "The timer chimes now. Start one in cook mode to check.")
        summary = store.summary()
        self.assertEqual((summary["to_check"], summary["open"], summary["stale"]), (1, 2, 1))
        self.assertGreaterEqual(summary["oldest_days"], 7)
        self.assertEqual(store.reports("active")[0]["id"], fixed)  # waiting on him: first
        listing = self.client.get("/apps/issues").text
        self.assertIn("Untouched", listing)
        page = self.client.get(f"/apps/issues/{fixed}").text
        self.assertIn("Does it work now?", page)
        self.assertIn("The timer chimes now.", page)
        self.client.post(f"/apps/issues/{fixed}/status", data={"status": "done", "note": "Checked: it works."})
        self.assertEqual(store.report(fixed)["status"], "done")
        self.assertNotIn("Does it work now?", self.client.get(f"/apps/issues/{fresh}").text)

    def test_to_do_lists_his_questions_not_reports_claude_works_on(self):
        """Studio's part of his To do list (api._notify_studio): questions waiting on him, yes; reports waiting for
        Claude, no (Dec 7: they padded the Ask-bar number with things that aren't his to do)."""
        from datetime import datetime
        from unittest import mock

        import api
        from apps.launcher import today
        questions = [{"id": 41, "report_id": 7, "question": "Choose a colour?"},
                     {"id": 42, "report_id": 8, "question": "Approve?", "action_label": "Confirm design"}]
        with mock.patch.object(api.studio_routes.store(), "open_questions", return_value=questions):
            items = api._notify_studio(1, admin=True)
            self.assertEqual(api._notify_studio(1, admin=False), [])
        self.assertEqual([i["title"] for i in items], ["#7: Choose a colour?", "Confirm design"])
        html = today.render(user_name="", now=datetime(2026, 11, 23, 9),
                            for_you=[dict(i, app_label="Studio", posted=False) for i in items]).body.decode()
        self.assertIn("/apps/issues/questions?first=41", html)
        self.assertNotIn("reports waiting", today.render(user_name="Curtis",
                                                               now=datetime(2026, 11, 23, 9)).body.decode())

    def test_to_do_does_not_list_legacy_laptop_session_as_his_work(self):
        import api

        report_id = self.add_report(title="Run the local setup")
        routes.store().set_status(report_id, "needs_session", "Needs a session on your laptop: run setup.")
        items = api._notify_studio(1, admin=True)
        self.assertEqual(items, [])
        self.assertEqual(api._notify_studio(1, admin=False), [])

    def test_execution_requirements_are_additive_and_old_rows_still_read(self):
        report_id = self.add_report(title="Use the private connector")
        store = routes.store()
        self.assertEqual(store.report(report_id)["execution_requirements"], [])
        store.set_execution_requirements(report_id, ["dieter_connector", "needs_gpu", "pc_repo", "pc_repo"])
        self.assertEqual(store.report(report_id)["execution_requirements"], ["dieter_connector", "needs_gpu", "pc_repo"])
        with self.assertRaisesRegex(ValueError, "pc_repo"):
            store.set_execution_requirements(report_id, ["arbitrary_path"])

    def test_question_can_store_a_short_action_and_destination(self):
        report_id = self.add_report()
        q = routes.store().ask(report_id, "Check these answers?", ["Keep", "Change"],
                               action_label="Check test answers", destination_url="/reviews/12")
        self.assertEqual(q["action_label"], "Check test answers")
        self.assertEqual(q["destination_url"], "/reviews/12")
        with self.assertRaisesRegex(ValueError, "inside Dieter"):
            routes.store().ask(report_id, "Open this?", destination_url="https://example.com")

    # ---------------------------------------------------------------- questions, Waiting on you, priority

    def notify_store(self):
        from core.notify.store import NotifyStore

        notify = NotifyStore(self.db)
        notify.after_post = None  # no push in tests
        return notify

    def test_studio_065_waiting_without_a_question_returns_to_progress(self):
        report_id = self.add_report()
        store = routes.store()
        store.set_status(report_id, "waiting", "Next is a session on his PC.")
        self.assertEqual(store.report(report_id)["status"], "in_progress")
        q = store.ask(report_id, "Which?", ["A", "B"])
        self.assertEqual(store.report(report_id)["status"], "waiting")
        store.answer(q["id"], "A")
        self.assertEqual(store.report(report_id)["status"], "in_progress")

    def test_studio_073_build_reply_can_close_a_report_or_ask(self):
        from core.chat import routes as chat_routes

        report_id = self.add_report()
        store = routes.store()
        store.set_status(report_id, "in_progress")
        build = {"id": 1, "user_id": 1, "report_id": report_id, "pull_request": None}
        with mock.patch.object(chat_routes, "_log"):
            self.assertIsNone(chat_routes._apply_report_status(build, "", "ignored", None))
            self.assertEqual(store.report(report_id)["status"], "in_progress")
            # waiting without a question stays In progress
            chat_routes._apply_report_status(build, "waiting", "Needs a PC session.", None)
            self.assertEqual(store.report(report_id)["status"], "in_progress")
            chat_routes._apply_report_status(build, "needs_session",
                                             "Needs a session on your laptop: install the helper.", None)
            self.assertEqual(store.report(report_id)["status"], "in_progress")
            self.assertEqual(store.report(report_id)["execution_requirements"], ["pc_repo"])
            # done with its own open pull request is refused
            chat_routes._apply_report_status(dict(build, pull_request=5), "done", "x", None)
            self.assertEqual(store.report(report_id)["status"], "in_progress")
            # the PR saved from this same merged build does not stop it closing the report
            chat_routes._apply_report_status(dict(build, pull_request=5), "done", "x", None, merged_pull_request=5)
            self.assertEqual(store.report(report_id)["status"], "done")
            store.set_status(report_id, "in_progress")
            chat_routes._apply_report_status(build, "done", "PRs merged, deploy ok. Reopen if it breaks.", None)
        report = store.report(report_id)
        self.assertEqual(report["status"], "done")
        self.assertIn("Reopen if it breaks", json.dumps(report, default=str))

    def test_a_question_makes_the_report_wait_on_him_and_his_answer_sends_it_back(self):
        from unittest import mock

        report_id = self.add_report()
        store = routes.store()
        store.set_status(report_id, "in_progress")
        notify = self.notify_store()
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            with mock.patch.object(routes, "_notify", return_value=notify):
                asked = connector.ask({"report_id": report_id, "question": "Own page or top of the Board?",
                                       "options": ["Own page", "Top of the Board"], "recommended": "Own page",
                                       "context": "Where the Now screen lives.", "assistant": "claude"})
                self.assertEqual(asked["report"]["status"], "Waiting on you")
                self.assertEqual(asked["report"]["questions_for_him"], 1)
                item = notify.item(admin, routes.question_key(asked["question_id"]))
                self.assertEqual((item["kind"], item["app"]), ("question", "studio"))
                self.assertIn("/apps/issues/questions?first=", item["url"])
                waiting = connector.open_questions({})["questions"]
                self.assertEqual([q["question"] for q in waiting], ["Own page or top of the Board?"])
                self.assertEqual(waiting[0]["recommended"], "Own page")
                self.assertEqual(store.summary()["questions"], 1)
                self.assertEqual(store.summary()["open"], 0)  # waiting on him isn't "waiting to be worked on"
                with self.assertRaises(ToolError):  # recommended must be one of the options
                    connector.ask({"report_id": report_id, "question": "Q?", "options": ["A", "B"],
                                   "recommended": "C", "assistant": "claude"})
                saved = connector.answer({"question_id": asked["question_id"], "answer": "Own page"})
                self.assertEqual(saved["report"]["status"], "In progress")
                self.assertEqual(saved["questions_left_on_report"], 0)
                self.assertIsNotNone(notify.item(admin, routes.question_key(asked["question_id"]))["done_at"])
                report = connector.get_report({"report_id": report_id})
                self.assertEqual(report["questions"][0]["answer"], "Own page")
                self.assertIn("Assistant: Own page", report["history"][-2]["note"])
                with self.assertRaises(ToolError):
                    connector.answer({"question_id": asked["question_id"], "answer": "again"})
        finally:
            reset_current_user_id(token)

    def test_studio_066_answer_my_questions_walks_one_at_a_time(self):
        first, second = self.add_report(title="First"), self.add_report(title="Second")
        store = routes.store()
        store.set_order(second, priority="high")
        q1 = store.ask(first, "Start step 1 now?", ["Yes", "No"], "Yes", asked_by="claude")
        q2 = store.ask(second, "Which order rule?", [], asked_by="chatgpt")
        self.assertEqual([q["id"] for q in store.open_questions()], [q2["id"], q1["id"]])  # high priority first
        page = self.client.get("/apps/issues/questions").text
        self.assertIn("Question 1 of 2", page)
        self.assertIn("Which order rule?", page)
        self.assertIn("ChatGPT asks", page)
        self.assertIn("Your answer", page)
        # Skip it: the next one shows, with its tap-to-answer options.
        page = self.client.get(f"/apps/issues/questions?skip={q2['id']}").text
        self.assertIn("Start step 1 now?", page)
        self.assertIn("Yes (recommended)", page)
        r = self.client.post(f"/apps/issues/questions/{q1['id']}/answer",
                             data={"choice": "Yes", "skip": str(q2["id"])}, follow_redirects=False)
        self.assertEqual(r.headers["location"], f"/apps/issues/questions?answered=1&ready={first}&skip={q2['id']}")
        page = self.client.get(r.headers["location"]).text
        self.assertIn("except the 1 you skipped", page)
        self.assertIn(f"last question on #{first}", page)
        self.assertEqual(store.report(first)["status"], "in_progress")
        # Back to the skipped one; an empty answer is refused; a typed one is saved.
        self.assertIn("Which order rule?", self.client.get("/apps/issues/questions").text)
        self.assertEqual(self.client.post(f"/apps/issues/questions/{q2['id']}/answer", data={}).status_code, 400)
        self.client.post(f"/apps/issues/questions/{q2['id']}/answer", data={"text": "Most unblocking first"})
        with mock.patch.object(routes, "_for_you", return_value=[]):
            self.assertIn("All caught up.", self.client.get("/apps/issues/questions").text)
        self.assertEqual(store.question(q2["id"])["answer"], "Most unblocking first")
        page = self.client.get(f"/apps/issues/{first}").text
        self.assertIn("Answered", page)
        self.assertIn("You: Yes", page)

    def test_studio_109_last_answer_goes_to_the_next_for_you_item(self):
        report_id = self.add_report()
        question = routes.store().ask(report_id, "Use the shared list?", ["Yes", "No"], "Yes")
        next_item = {"title": "Read overnight build summary", "url": "/apps/assistant/board"}
        with mock.patch.object(routes, "_for_you", return_value=[next_item]):
            response = self.client.post(f"/apps/issues/questions/{question['id']}/answer",
                                        data={"choice": "Yes"}, follow_redirects=False)
            self.assertEqual(response.headers["location"], next_item["url"])
            page = self.client.get("/apps/issues/questions").text
        self.assertNotIn("All caught up.", page)
        self.assertIn("Next: Read overnight build summary", page)

    def test_questions_page_is_caught_up_when_the_whole_for_you_list_is_empty(self):
        with mock.patch.object(routes, "_for_you", return_value=[]):
            page = self.client.get("/apps/issues/questions").text
        self.assertIn("All caught up.", page)
        self.assertIn("Nothing is waiting on you.", page)

    def test_confirmation_banner_stacks_its_sentences(self):
        report_id = self.add_report(title="A title long enough to wrap normally on a phone")
        with mock.patch.object(routes, "_for_you", return_value=[]):
            page = self.client.get(f"/apps/issues/questions?ready={report_id}&began=1").text
        self.assertIn('<div class="stack">', page)
        self.assertNotIn('<div class="row">\n      <div class="grow">That was the last question', page)

    def test_answering_on_the_report_page(self):
        report_id = self.add_report()
        q = routes.store().ask(report_id, "Keep the old page?", ["Keep", "Remove"], "Keep")
        page = self.client.get(f"/apps/issues/{report_id}").text
        self.assertIn("Questions for you", page)
        self.assertIn("Waiting on you", page)
        self.assertIn("1 question waiting on you", self.client.get("/apps/issues").text)
        r = self.client.post(f"/apps/issues/questions/{q['id']}/answer",
                             data={"choice": "Remove", "text": "nobody uses it", "back": "report"},
                             follow_redirects=False)
        self.assertEqual(r.headers["location"], f"/apps/issues/{report_id}")
        self.assertEqual(routes.store().question(q["id"])["answer"], "Remove (nobody uses it)")
        self.assertEqual(routes.store().report(report_id)["status"], "in_progress")  # back to Claude
        self.assertNotIn("Questions for you", self.client.get(f"/apps/issues/{report_id}").text)

    def test_studio_067_priority_and_order(self):
        low, first, then = self.add_report(title="Low"), self.add_report(title="First"), self.add_report(title="Then")
        store = routes.store()
        store.set_order(low, priority="low")
        store.set_order(first, priority="high")
        store.set_order(then, priority="high", after=[first])
        listed = [r["id"] for r in store.reports("active")]
        self.assertEqual(listed, [first, then, low])  # high first; one waiting on another after it
        self.assertEqual(store.report(then)["blocked_by"], [first])
        store.set_status(first, "done")
        self.assertEqual(store.report(then)["blocked_by"], [])
        self.assertEqual(store.report(then)["after"], [first])
        with self.assertRaises(Exception):
            store.set_order(low, priority="urgent")
        with self.assertRaises(Exception):
            store.set_order(low, after=[9999])
        # From his phone: one tap, and the after box.
        self.client.post(f"/apps/issues/{low}/order", data={"priority": "high"})
        self.assertEqual(store.report(low)["priority"], "high")
        self.client.post(f"/apps/issues/{low}/order", data={"after": f"#{then}, {first}"})
        self.assertEqual(store.report(low)["after"], sorted([then, first]))
        self.assertEqual(store.report(low)["priority"], "high")  # the after box leaves priority alone
        self.assertEqual(self.client.post(f"/apps/issues/{low}/order", data={"priority": "urgent"}).status_code, 400)
        page = self.client.get(f"/apps/issues/{low}").text
        self.assertIn("High priority", page)
        self.assertIn("Do it after reports", page)
        self.assertIn("Priority: High.", page)  # in the history
        listing = self.client.get("/apps/issues").text
        self.assertIn(f"after #{then}", listing)

    def test_studio_131_watching_reports_block_reports_after_them_until_done(self):
        # Studio #219 replaces #131's rule: a Watching report is still waiting on something, so the report after it
        # waits too, on the report page and in the build picker alike (review 65 of PR #584).
        first, then = self.add_report(title="Observe"), self.add_report(title="Next")
        store = routes.store()
        store.set_order(then, after=[first])
        self.assertEqual(store.report(then)["blocked_by"], [first])
        store.set_status(first, "watching", "Only a day of observation remains.")
        self.assertEqual(store.report(first)["status_label"], "Watching")
        self.assertEqual(store.report(then)["blocked_by"], [first])
        store.set_status(first, "done", "Observed.")
        self.assertEqual(store.report(then)["blocked_by"], [])

    def test_assistants_set_priority_and_order(self):
        first = self.add_report(title="First")
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            sent = connector.request_change({"title": "Now screen", "what": "x", "done_when": "y",
                                             "assistant": "claude", "priority": "low", "after": [first]})
            brief = connector.get_report({"report_id": sent["report_id"]})
            self.assertEqual((brief["priority"], brief["after"], brief["blocked_by"]), ("low", [first], [first]))
            changed = connector.set_priority({"report_id": sent["report_id"], "priority": "high", "after": []})
            self.assertEqual(changed["priority"], "high")
            self.assertNotIn("after", changed)
            with self.assertRaises(ToolError):
                connector.set_priority({"report_id": first, "priority": "urgent"})
            with self.assertRaises(ToolError):
                connector.request_change({"title": "x", "what": "x", "done_when": "y", "assistant": "claude",
                                          "priority": "urgent"})
            started = connector.start_now({"report_id": first})  # not set up in tests: says why, starts nothing
            self.assertFalse(started["started"])
        finally:
            reset_current_user_id(token)

    def test_old_addresses_redirect(self):
        for old, new in (("/apps/assistant/feedback", "/apps/issues"), ("/apps/assistant/feedback/7", "/apps/issues/7"),
                         ("/apps/issues/workers", "/apps/issues")):
            r = self.client.get(old, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (303, new))




def served_paths(routes, prefix=""):
    """Every path the app answers. Newer FastAPI keeps routers added with include_router nested, so look inside."""
    paths = set()
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            context = getattr(route, "include_context", None)
            paths |= served_paths(inner.routes, prefix + (getattr(context, "prefix", "") or ""))
        elif getattr(route, "path", None) is not None:
            paths.add(prefix + route.path)
    return paths

class StartNowTests(unittest.TestCase):
    """Start now: one tap hands a report to Claude Code (the Chat page's builds) instead of the twice-a-day run."""

    def setUp(self):
        import os
        from unittest import mock

        from core.chat import routes as chat_routes

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "start.db"))
        self.db.init()
        self.saved = dict(routes._state)
        self.chat_routes = chat_routes
        self.saved_chat = dict(chat_routes._setup)
        routes.configure(self.db, require_admin=lambda request: None)
        self.dispatched = []
        chat_routes.configure(self.db, answer=None, dispatch=self.dispatched.append)
        self.token = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.report_id = self.db.add_app_feedback_report(
            title="Timer", area="Kitchen / Recipes", page_url="/apps/recipes", page_title="Kitchen",
            reporter_name="Curtis", reporter_email="", raw_feedback="The timer didn't ring.")

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved)
        self.chat_routes._setup.clear()
        self.chat_routes._setup.update(self.saved_chat)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def start(self):
        return self.client.post(f"/apps/issues/{self.report_id}/start", follow_redirects=False)

    def test_start_now_starts_one_build_with_the_report_in_its_conversation(self):
        page = self.client.get(f"/apps/issues/{self.report_id}")
        self.assertIn(f"/apps/issues/{self.report_id}/start", page.text)
        self.assertIn("Start now", page.text)
        self.assertEqual(self.start().status_code, 303)
        self.assertEqual(len(self.dispatched), 1)  # only the build number goes to GitHub
        self.assertIsInstance(self.dispatched[0], int)
        report = StudioStore(self.db).report(self.report_id)
        self.assertEqual(report["status"], "in_progress")
        chat_id = routes._chat_id(report)
        run = self.chat_routes.builds().for_run(self.dispatched[0])
        self.assertIn(f"Studio report #{self.report_id}", run["request"])
        self.assertIn("docs/claude_runs.md", run["request"])
        self.assertIn("The timer didn't ring.", run["conversation"][0]["text"])
        self.assertNotIn(f"report #{self.report_id} now:", " ".join(m["text"] for m in run["conversation"]))  # nothing answered yet
        page = self.client.get(f"/apps/issues/{self.report_id}")
        self.assertIn("Starting", page.text)
        self.assertIn(f"/chat/{chat_id}", page.text)
        self.assertNotIn(f"/apps/issues/{self.report_id}/start", page.text)

        # A second tap while it's running starts nothing.
        self.start()
        self.assertEqual(len(self.dispatched), 1)

        # Claude replies: the page says so, and he can start again in the same conversation.
        self.chat_routes.builds().update(self.dispatched[0], reply="Opened #200.", pull_request=200)
        page = self.client.get(f"/apps/issues/{self.report_id}")
        self.assertIn("Claude replied", page.text)
        self.assertIn("Start again", page.text)
        # He answers a question: the next build reads his answer in its conversation (builds have no Studio tools).
        studio = StudioStore(self.db)
        q = studio.ask(self.report_id, "Ring twice or once?", ["Twice", "Once"], asked_by="claude")
        studio.answer(q["id"], "Twice")
        studio.set_status(self.report_id, "in_progress")
        self.start()
        self.assertEqual(len(self.dispatched), 2)
        self.assertEqual(routes._chat_id(StudioStore(self.db).report(self.report_id)), chat_id)
        run = self.chat_routes.builds().for_run(self.dispatched[1])
        text = " ".join(m["text"] for m in run["conversation"])
        self.assertIn("Ring twice or once?", text)
        self.assertIn("A: Twice", text)
        self.assertIn("no Studio tools", run["request"])

    def test_studio_130_first_build_gets_open_reports_and_duplicate_is_folded(self):
        target = self.db.add_app_feedback_report(
            title="[Claude] Make timers reliable", area="Kitchen / Recipes", page_url="", page_title="",
            reporter_name="Claude", reporter_email="", raw_feedback="Keep timer alerts working after navigation.")
        curtis_report = self.db.add_app_feedback_report(
            title="Another recipe problem", area="Kitchen / Recipes", page_url="", page_title="",
            reporter_name="Curtis", reporter_email="", raw_feedback="A separate thing Curtis reported himself.")
        self.start()
        build_id = self.dispatched[0]
        run = self.chat_routes.builds().for_run(build_id)
        candidate = next(r for r in run["open_reports"] if r["id"] == target)
        self.assertEqual(candidate["summary"], "Keep timer alerts working after navigation.")
        self.assertFalse(candidate["filed_by_curtis"])
        self.assertTrue(next(r for r in run["open_reports"] if r["id"] == curtis_report)["filed_by_curtis"])

        app = FastAPI()
        app.include_router(self.chat_routes.router)
        client = TestClient(app)
        with mock.patch.object(self.chat_routes.chat_builds, "token_ok", lambda t: True), \
                mock.patch.object(self.chat_routes, "sweep_idle", return_value=0):
            response = client.post(f"/chat/api/builds/{build_id}", json={
                "status": "replied", "reply": f"This belongs in #{target}.",
                "merge_into": target, "merge_text": "The timer did not ring after leaving its page."})
        self.assertEqual(response.status_code, 200)
        source = StudioStore(self.db).report(self.report_id)
        folded = StudioStore(self.db).report(target)
        self.assertEqual(source["status"], "done")
        self.assertIn(f"Merged into #{target}", json.dumps(source["history"]))
        self.assertIn(f"From #{self.report_id}", json.dumps(folded["history"]))
        row = self.chat_routes.builds()._row(build_id)
        self.assertEqual((row["nothing_built"], row["outcome"]), (1, "merged_duplicate"))
        self.assertEqual(len(self.dispatched), 1)  # carrying the note over never starts the target

        # Only the first build gets the comparison list; later builds carry on normally.
        again = self.chat_routes.builds().start(routes._chat_id(source), "again", report_id=self.report_id)
        self.assertNotIn("open_reports", self.chat_routes.builds().for_run(again["id"]))

    def test_studio_148_merge_preserves_dependencies_atomically_and_is_retry_safe(self):
        studio = StudioStore(self.db)
        prerequisite = self.db.add_app_feedback_report(
            title="Prerequisite", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="First work")
        target = self.db.add_app_feedback_report(
            title="Target", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="Unfinished canonical work")
        downstream = self.db.add_app_feedback_report(
            title="Downstream", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="Must remain blocked")
        studio.set_order(self.report_id, after=[prerequisite])
        studio.set_order(downstream, after=[self.report_id])

        def interrupted():
            raise RuntimeError("simulated interruption")

        with self.assertRaises(RuntimeError):
            studio.merge_duplicate(self.report_id, target, "Carry this over.", build_id=901,
                                   before_commit=interrupted)
        self.assertNotEqual(studio.report(self.report_id)["status"], "done")
        self.assertEqual(studio.report(target)["after"], [])
        self.assertEqual(studio.report(downstream)["after"], [self.report_id])

        self.assertTrue(studio.merge_duplicate(self.report_id, target, "Carry this over.", build_id=901))
        self.assertTrue(studio.merge_duplicate(self.report_id, target, "Carry this over.", build_id=901))
        self.assertEqual(studio.report(target)["after"], [prerequisite])
        self.assertEqual(studio.report(downstream)["after"], [target])
        self.assertEqual(studio.report(downstream)["blocked_by"], [target])
        self.assertEqual(sum(h["action"] == "merged_report" for h in studio.report(target)["history"]), 1)

        cycle_source = self.db.add_app_feedback_report(
            title="Cycle source", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="Source")
        cycle_target = self.db.add_app_feedback_report(
            title="Cycle target", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="Target")
        cycle_prerequisite = self.db.add_app_feedback_report(
            title="Cycle prerequisite", area="Assistant", page_url="", page_title="", reporter_name="Claude",
            reporter_email="", raw_feedback="Prerequisite")
        studio.set_order(cycle_source, after=[cycle_prerequisite])
        studio.set_order(cycle_prerequisite, after=[cycle_target])
        with self.assertRaisesRegex(Exception, "dependency cycle"):
            studio.merge_duplicate(cycle_source, cycle_target, "Would make a cycle.", build_id=902)
        self.assertNotEqual(studio.report(cycle_source)["status"], "done")
        self.assertEqual(studio.report(cycle_target)["after"], [])

    def test_studio_303_duplicate_target_must_be_buildable(self):
        studio = StudioStore(self.db)
        for status in ("watching", "waiting", "done"):
            target = self.db.add_app_feedback_report(
                title=f"{status} target", area="Assistant", page_url="", page_title="", reporter_name="Claude",
                reporter_email="", raw_feedback="Target")
            self.db.connect().execute("UPDATE app_feedback_reports SET status = ? WHERE id = ?", (status, target))
            self.db._commit()
            with self.assertRaisesRegex(Exception, "active reports"):
                studio.merge_duplicate(self.report_id, target, "Carry this over.")
            self.assertNotEqual(studio.report(self.report_id)["status"], "done")

    def test_build_reply_is_noted_on_the_report(self):
        self.start()
        app = FastAPI()
        app.include_router(self.chat_routes.router)
        client = TestClient(app)
        with mock.patch.object(self.chat_routes.chat_builds, "token_ok", lambda t: True):
            r = client.post(f"/chat/api/builds/{self.dispatched[0]}",
                            json={"status": "replied", "reply": "Opened it. Next: step 3.", "pull_request": 201})
            self.assertEqual(r.status_code, 200)
            client.post(f"/chat/api/builds/{self.dispatched[0]}", json={"progress": "late line"})  # no second note
        notes = [h["summary"] for h in StudioStore(self.db).report(self.report_id)["history"]
                 if h.get("action") == "claude_replied"]
        self.assertEqual(len(notes), 1)
        self.assertIn("pull request #201", notes[0])
        self.assertIn("Next: step 3.", notes[0])

    def test_studio_103_codex_reply_refreshes_heartbeat_before_picker(self):
        self.start()
        build_id = self.dispatched[0]
        builds = self.chat_routes.builds()
        builds.codex_checkin({"worker_id": "test"})
        builds._set(build_id, model="codex", claimed_by_worker="test")
        builds._conn().execute("UPDATE dieter_codex_workers SET seen_at=?", (time.time() - 600,))
        self.db._commit()
        app = FastAPI()
        app.include_router(self.chat_routes.router)
        client = TestClient(app)
        alive_when_picked = []

        def picked(user_id):
            alive_when_picked.append(self.chat_routes.builds().codex_alive(user_id))
            return 0

        with mock.patch.object(self.chat_routes.chat_builds, "token_ok", lambda t: True), \
                mock.patch.object(self.chat_routes, "sweep_chain"), \
                mock.patch.object(self.chat_routes, "sweep_idle", side_effect=picked):
            response = client.post(f"/chat/api/builds/{build_id}",
                                   json={"status": "replied", "reply": "Finished.", "worker_id": "test"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(alive_when_picked, [True])

    def test_studio_114_held_pull_request_closes_after_merge(self):
        self.start()
        app = FastAPI()
        app.include_router(self.chat_routes.router)
        client = TestClient(app)
        build_id = self.dispatched[0]
        self.chat_routes._setup["pr_state"] = lambda work: "open"
        with mock.patch.object(self.chat_routes.chat_builds, "token_ok", lambda t: True):
            client.post(f"/chat/api/builds/{build_id}", json={
                "status": "replied", "reply": "Ready and waiting for merge.", "pull_request": 208,
                "report_status": "done", "status_note": "Merged and live. Reopen if held builds stay visible."})
        row = self.chat_routes.builds()._row(build_id)
        self.assertEqual((row["report_done_after_merge"], row["chain_done"]), (1, 0))
        self.assertEqual(StudioStore(self.db).report(self.report_id)["status"], "in_progress")
        self.chat_routes._setup["pr_state"] = lambda work: "merged"
        self.chat_routes.sweep_chain(1)
        report = StudioStore(self.db).report(self.report_id)
        self.assertEqual(report["status"], "done")
        self.assertIn("Reopen if held builds", json.dumps(report, default=str))

    def test_not_set_up_shows_why_and_starts_nothing(self):
        import os

        os.environ["DIETER_GITHUB_TOKEN"] = ""
        page = self.client.get(f"/apps/issues/{self.report_id}")
        self.assertIn("isn't set up yet (DIETER_GITHUB_TOKEN missing", page.text)
        self.assertNotIn(f"/apps/issues/{self.report_id}/start", page.text)
        self.start()
        self.assertEqual(self.dispatched, [])
        report = StudioStore(self.db).report(self.report_id)
        self.assertEqual((report["status"], routes._chat_id(report)), ("open", None))

    def test_done_reports_have_no_button(self):
        StudioStore(self.db).set_status(self.report_id, "done")
        self.assertNotIn("Start now", self.client.get(f"/apps/issues/{self.report_id}").text)
        self.start()
        self.assertEqual(self.dispatched, [])

    def test_studio_387_report_page_stops_queued_starting_and_working_builds(self):
        from unittest import mock
        for status in ("queued", "starting", "working"):
            with self.subTest(status=status):
                self.start()
                build_id = self.dispatched[-1]
                self.chat_routes.builds()._set(build_id, status=status)
                page = self.client.get(f"/apps/issues/{self.report_id}")
                self.assertIn(f'/apps/issues/{self.report_id}/stop-build', page.text)
                response = self.client.post(f"/apps/issues/{self.report_id}/stop-build", follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(self.chat_routes.builds()._row(build_id)["status"], "stopped")
                self.assertIn(f"Build #{build_id} stopped by User #1 via Studio report Stop button",
                              self.client.get(f"/apps/issues/{self.report_id}").text)
                from apps.issues import connector
                with mock.patch.object(connector, "_admin"):
                    stops = connector.get_report({"report_id": self.report_id})["build_stops"]
                self.assertEqual(stops[0]["build_id"], build_id)
                self.assertEqual(routes.store().build_stops(self.report_id, 2), [])


class CodexRetiredTests(unittest.TestCase):
    def test_main_app_has_no_codex_worker_routes(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        paths = served_paths(api.app.routes)
        self.assertIn("/apps/issues", paths)  # sees Studio's own routes, so the checks below mean something
        self.assertFalse([p for p in paths if p.startswith("/api/app-feedback")])
        self.assertNotIn("/apps/issues/{report_id}/send", paths)  # GitHub sending is retired too
        self.assertFalse(Path(api.__file__).with_name("scripts").joinpath("run_codex_feedback_worker.py").exists())


if __name__ == "__main__":
    unittest.main()
