"""Studio #355 Phase 1: shared Ask Deeter view and bounded, owner-bound threads."""

import secrets
import time
import unittest
import uuid
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest import mock

from fastapi.testclient import TestClient

from apps.assistant.repos import Repos
from core.chat import routes
from core.conversation import CompanionBroker, CompanionError, IncludedProvider, ThreadStore
from database import reset_current_user_id, set_current_user_id


REAL_PROVIDERS = routes.ASK_PROVIDERS


class AskDeeterConversationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db

    def setUp(self):
        self.users = []
        for label in ("owner", "other"):
            user_id = self.db.create_user(f"ask-{label}-{uuid.uuid4().hex[:8]}@example.com", label, "x", "member")
            self.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
            self.db.connect().commit()
            self.users.append(user_id)
        self.calls = []
        self.provider = ({"id": "fake", "label": "Deterministic test", "models": ("fake-1",),
                          "available": True, "reason": ""},)

        def answer(thread, history, text):
            self.calls.append((dict(thread), list(history), text))
            return {"text": "A **bounded** answer with `code` and [help](https://example.com).",
                    "provider": "fake", "model": "fake-1"}

        providers = mock.patch.object(routes, "ASK_PROVIDERS", self.provider)
        adapter = mock.patch.object(routes, "_ask_answer", answer)
        providers.start(); adapter.start()
        self.addCleanup(providers.stop); self.addCleanup(adapter.stop)

    def browser(self, who=0):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.users[who], self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def device_token(self, who=0, label="Ask Deeter test companion"):
        token = set_current_user_id(self.users[who])
        try:
            return Repos(self.db).create_token(label)
        finally:
            reset_current_user_id(token)

    def new_thread(self, client, source="studio"):
        made = client.post("/ask/api/threads", json={"source": source, "source_path": "/apps/issues"})
        self.assertEqual(200, made.status_code, made.text)
        return made.json()["id"]

    def choose_fake(self, client, thread):
        chosen = client.post(f"/ask/api/threads/{thread}/route", json={"provider": "fake", "model": "fake-1"})
        self.assertEqual(200, chosen.status_code, chosen.text)

    def test_open_list_model_choice_and_status_make_no_provider_request(self):
        client = self.browser()
        page = client.get("/ask?source=studio")
        self.assertEqual(200, page.status_code)
        for text in ("Ask Deeter", "Conversation history", "No provider request is made until you send"):
            self.assertIn(text, page.text)
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        self.assertEqual([], self.calls)
        self.assertEqual(200, client.get(f"/ask/api/threads/{thread}").status_code)
        self.assertEqual([], self.calls)

    def test_unavailable_routes_explain_setup_and_send_stays_disabled(self):
        unavailable = ({"id": "chatgpt", "label": "ChatGPT / Codex", "models": (), "available": False,
                        "reason": "The laptop companion is offline. Start the Ask Deeter companion."},)
        with mock.patch.object(routes, "ASK_PROVIDERS", unavailable):
            page = self.browser().get("/ask?source=studio").text
        self.assertIn("The laptop companion is offline", page)
        self.assertIn('id="ask-conversation-send" disabled', page)
        self.assertIn("Choose a provider to see its connection status", page)

    def test_companion_device_routes_use_bearer_auth_without_browser_cookies(self):
        client = TestClient(self.api.app, follow_redirects=False)
        invalid = client.post("/ask/api/companion/heartbeat", headers={"Authorization": "Bearer wrong"},
                              json={"models": ["gpt-test"], "evidence": "verified locally"})
        self.assertEqual(401, invalid.status_code, invalid.text)
        self.assertNotEqual("/login", invalid.headers.get("location"))

        device = self.device_token()
        headers = {"Authorization": f"Bearer {device}"}
        heartbeat = client.post("/ask/api/companion/heartbeat", headers=headers,
                                json={"models": ["gpt-test"], "evidence": "verified locally"})
        self.assertEqual(200, heartbeat.status_code, heartbeat.text)
        claimed = client.post("/ask/api/companion/claim", headers=headers)
        self.assertEqual(200, claimed.status_code, claimed.text)
        with mock.patch.object(routes._ask_companion, "claim", return_value=None) as wait_claim:
            omitted = client.post("/ask/api/companion/wait", headers=headers,
                                  json={"models": ["gpt-test"], "evidence": "verified locally"})
            short = client.post("/ask/api/companion/wait", headers=headers,
                                json={"models": ["gpt-test"], "evidence": "verified locally", "wait_seconds": 0})
            long_poll = client.post("/ask/api/companion/wait", headers=headers,
                                    json={"models": ["gpt-test"], "evidence": "verified locally", "wait_seconds": 25})
        self.assertEqual(426, omitted.status_code, omitted.text)
        self.assertEqual(200, short.status_code, short.text)
        self.assertEqual({"job": None}, short.json())
        self.assertEqual(426, long_poll.status_code, long_poll.text)
        wait_claim.assert_called_once_with(self.users[0], mock.ANY, wait_seconds=0)

    def test_companion_wait_does_not_commit_another_writers_transaction(self):
        device = self.device_token()
        owner, other = self.users
        conn = self.db.connect()
        token_id = conn.execute("SELECT id FROM assistant_device_tokens WHERE user_id=?", (owner,)).fetchone()[0]
        broker = CompanionBroker()
        body = {"models": ["gpt-test"], "evidence": "verified locally", "wait_seconds": 0}
        start = Barrier(2, timeout=5)

        def check_in():
            start.wait()
            return routes.ask_companion_wait(body, f"Bearer {device}")

        with mock.patch.object(routes, "_ask_companion", broker), ThreadPoolExecutor(max_workers=2) as pool:
            # Some writers use the shared connection directly before calling db._commit().
            conn.execute("UPDATE users SET display_name='pending' WHERE id=?", (other,))
            try:
                polls = [pool.submit(check_in) for _ in range(2)]
                for poll in polls:
                    self.assertEqual({"job": None}, poll.result(timeout=5))
                self.assertTrue(conn.in_transaction)
                self.assertIsNotNone(broker.capability(owner, worker_id=f"device-{token_id}"))
            finally:
                conn.rollback()
            self.assertEqual("other", self.db.get_user_by_id(other)["display_name"])

            # Catch up on last_used exactly once when the connection is free.
            before = conn.total_changes
            polls = [pool.submit(check_in) for _ in range(2)]
            for poll in polls:
                self.assertEqual({"job": None}, poll.result(timeout=5))
            self.assertEqual(before + 1, conn.total_changes)
            self.assertFalse(conn.in_transaction)

            ctx = set_current_user_id(owner)
            try:
                Repos(self.db).revoke_token(token_id)
            finally:
                reset_current_user_id(ctx)
            for invalid in (device, "dtr_unknown"):
                self.assertEqual(401, routes.ask_companion_wait(body, f"Bearer {invalid}").status_code)

    def test_simultaneous_lab_lookups_only_serve_the_paired_device(self):
        paired = self.device_token(label="Bertha worker")
        laptop = self.device_token()
        body = {"models": ["gpt-test"], "evidence": "verified locally", "wait_seconds": 0, "lab_version": 2}
        start = Barrier(2, timeout=5)

        def lookup(lane, owner):
            # Line up the reads after both devices have authenticated.
            start.wait()
            return self.api._conversation_companion_lane(lane, owner)

        with mock.patch.object(routes, "_ask_companion", CompanionBroker()), \
                mock.patch.object(routes, "_ask_companion_lanes", lookup), \
                mock.patch.dict(routes._lab_versions), \
                mock.patch.object(routes, "lab_store") as store, ThreadPoolExecutor(max_workers=2) as pool:
            store.return_value.directive.side_effect = lambda *a, **kw: {"start": {"run": 42}}
            for _ in range(10):
                polls = [pool.submit(routes.ask_companion_wait, body, f"Bearer {token}")
                         for token in (paired, laptop)]
                self.assertEqual({"job": None, "lab": {"version": 2, "start": {"run": 42}}},
                                 polls[0].result(timeout=5))
                self.assertEqual({"job": None}, polls[1].result(timeout=5))

    def test_paired_waits_schedule_one_step_while_studio_checks_for_repairs(self):
        from apps.issues.lab_fixes import LabFixes

        owner = self.users[0]
        auth = f"Bearer {self.device_token(label='Bertha worker')}"
        self.api._conversation_companion_identity(auth)  # warm up the last-used timestamp
        body = {"models": ["gpt-test"], "evidence": "verified locally", "wait_seconds": 0, "lab_version": 2}
        start = Barrier(2, timeout=5)

        def check_in():
            start.wait()
            return routes.ask_companion_wait(body, auth)

        with mock.patch.object(routes, "_ask_companion", CompanionBroker()), \
                mock.patch.dict(routes._lab_versions), ThreadPoolExecutor(max_workers=3) as pool:
            store = routes.lab_store()
            campaign = store.start_campaign(owner, "kiwi_autonomous_ladder")["campaign_id"]
            queue = store._queue

            def queue_during_refresh(conn, *args):
                run = queue(conn, *args)
                # The clock uses the app connection. It must not join the open Lab transaction.
                pool.submit(LabFixes(self.db).waiting_runs).result(timeout=5)
                self.assertFalse(self.db.connect().in_transaction)
                return run

            with mock.patch.object(store, "_queue", queue_during_refresh), \
                    mock.patch.object(self.db, "after_commit") as backup:
                polls = [pool.submit(check_in) for _ in range(2)]
                first, second = (poll.result(timeout=10) for poll in polls)
                backup.assert_called_once_with()
            self.assertEqual(first, second)
            self.assertEqual(campaign, first["lab"]["start"]["campaign"])
            rows = self.db.connect().execute("SELECT id FROM lab_runs WHERE campaign_id=?", (campaign,)).fetchall()
            self.assertEqual([first["lab"]["start"]["run"]], [row[0] for row in rows])

    def test_bertha_lane_is_pinned_to_its_device_and_reports_status(self):
        bertha_token = self.device_token(label="Bertha worker")
        laptop_token = self.device_token(0)
        bertha = self.api._conversation_companion_identity(f"Bearer {bertha_token}")
        laptop = self.api._conversation_companion_identity(f"Bearer {laptop_token}")
        self.assertEqual(bertha["worker_id"], self.api._conversation_companion_lane("bertha", self.users[0]))
        self.assertIsNone(self.api._conversation_companion_lane("bertha", self.users[1]))
        broker = CompanionBroker(wait_seconds=3)
        client = self.browser(0)

        def lane():
            token = set_current_user_id(self.users[0])
            try:
                return next(p for p in routes._ask_providers("general.ask") if p["id"] == "bertha")
            finally:
                reset_current_user_id(token)

        with mock.patch.object(routes, "ASK_PROVIDERS", REAL_PROVIDERS), \
                mock.patch.object(routes, "_ask_answer", None), mock.patch.object(routes, "_ask_companion", broker), \
                mock.patch.object(routes, "_ask_companion_lanes", self.api._conversation_companion_lane):
            self.assertEqual("offline", lane()["status"])
            broker.heartbeat(self.users[0], laptop["worker_id"], ["laptop-model"], "ok")
            self.assertEqual("offline", lane()["status"])  # another device does not make Bertha online
            broker.heartbeat(self.users[0], bertha["worker_id"], ["bertha-model"], "ok")
            self.assertEqual(("bertha-model",), lane()["models"])
            self.assertTrue(lane()["available"])
            thread = self.new_thread(client, "kitchen")
            chosen = client.post(f"/ask/api/threads/{thread}/route", json={"provider": "bertha", "model": "laptop-model"})
            self.assertEqual(409, chosen.status_code)
            chosen = client.post(f"/ask/api/threads/{thread}/route", json={"provider": "bertha", "model": "bertha-model"})
            self.assertEqual(200, chosen.status_code, chosen.text)
            with ThreadPoolExecutor(max_workers=1) as executor:
                sent = executor.submit(client.post, f"/ask/api/threads/{thread}/send", json={"text": "harmless test"})
                job = None
                while not job:
                    broker.heartbeat(self.users[0], laptop["worker_id"], ["laptop-model"], "ok")
                    self.assertIsNone(broker.claim(self.users[0], laptop["worker_id"]))
                    job = broker.claim(self.users[0], bertha["worker_id"])
                    time.sleep(0.01)
                self.assertEqual("busy", lane()["status"])
                self.assertFalse(lane()["available"])
                broker.complete(self.users[0], bertha["worker_id"], job["id"],
                                {"provider": "bertha", "model": "bertha-model", "text": "from Bertha"})
                response = sent.result(timeout=5)
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual("bertha", response.json()["metadata"]["provider"])
            self.assertEqual("subscription", response.json()["metadata"]["route"])
            self.assertEqual("online", lane()["status"])

    def test_foreign_device_cannot_complete_another_users_job(self):
        client = TestClient(self.api.app, follow_redirects=False)
        owner_token = self.device_token(0)
        foreign_token = self.device_token(1)
        owner = self.api._conversation_companion_identity(f"Bearer {owner_token}")
        broker = routes._ask_companion
        job_id = "foreign-device-test"
        broker._jobs[job_id] = {"id": job_id, "user_id": str(self.users[0]), "provider": "chatgpt",
                                "model": "gpt-test", "messages": [], "state": "claimed", "result": None,
                                "worker_id": owner["worker_id"]}
        self.addCleanup(broker._jobs.pop, job_id, None)

        response = client.post(f"/ask/api/companion/{job_id}/complete",
                               headers={"Authorization": f"Bearer {foreign_token}"},
                               json={"provider": "chatgpt", "model": "gpt-test", "text": "No access"})
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("claimed", broker._jobs[job_id]["state"])

    def test_reported_codex_timeout_releases_the_pending_turn(self):
        broker = CompanionBroker(wait_seconds=3)
        broker.heartbeat("owner", "laptop", ["gpt-test"], "test evidence")
        with ThreadPoolExecutor(max_workers=1) as executor:
            with broker._condition:
                turn = executor.submit(broker.submit, "owner", "chatgpt", "gpt-test", [])
                self.assertTrue(broker._condition.wait_for(lambda: bool(broker._jobs), timeout=1))
                job = broker.claim("owner", "laptop")
                broker.complete("owner", "laptop", job["id"],
                                {"provider": "chatgpt", "model": "gpt-test", "failure": "codex_timeout"})
            with self.assertRaisesRegex(CompanionError, "Codex on the laptop did not finish in time"):
                turn.result(timeout=1)
        self.assertEqual({}, broker._jobs)

    def test_subscription_preview_is_only_visible_to_the_owner_in_the_active_thread(self):
        owner, other = self.browser(0), self.browser(1)
        thread = self.new_thread(owner, "kitchen")
        broker = CompanionBroker(wait_seconds=5)
        broker.heartbeat(self.users[0], "laptop", ["gpt-test"], "test evidence")
        result = {"provider": "chatgpt", "model": "gpt-test"}
        with ThreadPoolExecutor(max_workers=1) as executor, mock.patch.object(routes, "_ask_companion", broker):
            with broker._condition:
                pending = executor.submit(broker.submit, self.users[0], "chatgpt", "gpt-test", [], thread_id=thread)
                self.assertTrue(broker._condition.wait_for(lambda: bool(broker._jobs), timeout=1))
                job = broker.claim(self.users[0], "laptop")
            self.assertTrue(job["stream"])
            broker.complete(self.users[0], "laptop", job["id"], {**result, "preview": "First words"})
            endpoint = f"/ask/api/threads/{thread}/preview"
            self.assertEqual("First words", owner.get(endpoint).json()["text"])
            self.assertEqual("", other.get(endpoint).json()["text"])
            self.assertFalse(pending.done())
            broker.complete(self.users[0], "laptop", job["id"], {**result, "text": "First words and the rest"})
            self.assertEqual("First words and the rest", pending.result(timeout=1)["text"])
            self.assertEqual("", owner.get(endpoint).json()["text"])

    def test_full_conversation_has_only_its_own_composer(self):
        page = self.browser().get("/ask?source=studio").text
        self.assertEqual(1, page.count('id="ask-conversation-form"'))
        self.assertNotIn('id="ask-open"', page)
        self.assertNotIn('id="ask-sheet"', page)

    def test_thread_labels_are_validated_and_never_replayed(self):
        client = self.browser()
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        url = f"/ask/api/threads/{thread}"
        read = {"tool": "assistant_search_projects", "args": {"query": "green tea", "include_archived": False}}
        for calls, expected in (
                ([dict(read, output="unused", token="unused")], [read]), ([], []),
                ([read, read], [read, read]), ([read, {"tool": "save_change", "args": {}}], None),
                ([dict(read, args={"query": "Bearer fake"})], None),
                ([dict(read, args={"query": "x" * 121})], None),
                ([dict(read, args={"query": "tea", "token": "unused"})], None),
                ([dict(read, args={"query": ["tea"]})], None),
                ([{"tool": "studio_get_report", "args": {"report_id": True}}], None),
                ([{"tool": "trainer_aerobic_history", "args": {"weeks": 53}}], None)):
            result = dict(text="Which project?", provider="fake", model="fake-1", tool_calls=calls)
            with mock.patch.object(routes, "_ask_answer", return_value=result) as adapter:
                sent = client.post(url + "/send", json={"text": "Which?", "tool_calls": [read]})
            self.assertEqual(sent.status_code, 200)
            self.assertNotIn("tool_calls", sent.json()["metadata"])
            self.assertTrue(all(set(m) == {"role", "text"} for m in adapter.call_args.args[1]))
            saved = client.get(url).json()["messages"][-1]["metadata"]
            self.assertEqual(saved["tool_calls"], expected)

    def test_send_is_the_only_provider_operation_and_records_actual_route(self):
        client = self.browser()
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        sent = client.post(f"/ask/api/threads/{thread}/send", json={"text": "Show me code"})
        self.assertEqual(200, sent.status_code, sent.text)
        self.assertEqual("fake-1", sent.json()["metadata"]["model"])
        self.assertEqual(1, len(self.calls))
        saved = client.get(f"/ask/api/threads/{thread}").json()["messages"]
        self.assertEqual(["user", "assistant"], [item["role"] for item in saved])
        page = client.get(f"/ask?thread={thread}").text
        self.assertIn("Show me code", page)
        self.assertIn("fake-1", page)
        token = set_current_user_id(self.users[0])
        try:
            turns = ThreadStore(self.db).recent_turns()
        finally:
            reset_current_user_id(token)
        turn = turns[0]
        self.assertEqual("answered", turn["outcome"])
        self.assertEqual("fake-1", turn["actual_model"])
        self.assertEqual("subscription", turn["route"])
        self.assertIsNone(turn["first_token_ms"])
        self.assertEqual({}, turn["stage_ms"])
        self.assertNotIn("Show me code", str(turn))
        self.assertNotIn("bounded", str(turn))

        turn_id = sent.json()["metadata"]["turn_id"]
        rendered = client.post(f"/ask/api/threads/{thread}/rendered",
                               json={"turn_id": turn_id, "full_render_ms": 321})
        self.assertEqual(200, rendered.status_code, rendered.text)
        token = set_current_user_id(self.users[0])
        try:
            self.assertEqual(321, ThreadStore(self.db).recent_turns()[0]["full_render_ms"])
        finally:
            reset_current_user_id(token)

    def test_successful_final_delivery_uses_one_persistence_notification(self):
        client = self.browser()
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        notifications = []
        previous = self.db.after_commit
        self.db.after_commit = lambda: notifications.append(1)
        self.addCleanup(setattr, self.db, "after_commit", previous)

        notifications.clear()
        sent = client.post(f"/ask/api/threads/{thread}/send", json={"text": "Show me code"})

        self.assertEqual(200, sent.status_code, sent.text)
        self.assertEqual(3, len(notifications))  # user admission, pending state, atomic final delivery
        saved = client.get(f"/ask/api/threads/{thread}").json()
        self.assertEqual("ready", saved["thread"]["status"])
        self.assertEqual(["user", "assistant"], [item["role"] for item in saved["messages"]])

    def test_subscription_thread_resolves_the_current_page_on_each_turn(self):
        client = self.browser()
        thread = self.new_thread(client, "kitchen")
        self.choose_fake(client, thread)
        broker = mock.Mock()
        broker.capability.return_value = None
        broker.submit.return_value = {"provider": "fake", "model": "fake-1", "text": "Answer"}
        paths = ("/apps/recipes/meals/12", "/apps/issues/34")
        contexts = ("Recipe with bake directions", "Studio report with status")
        with mock.patch.object(routes, "_ask_answer", None), mock.patch.object(routes, "_ask_companion", broker), \
             mock.patch.object(routes, "_ask_page_context", side_effect=contexts) as resolve:
            for path in paths:
                page = client.get("/ask", params={"thread": thread, "return_to": path, "source": "issues"})
                self.assertIn(f'data-page="{path}"', page.text)
                response = client.post(f"/ask/api/threads/{thread}/send", json={"text": "What about this?", "page": path})
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([call.args[1] for call in resolve.call_args_list], list(paths))
        for call, context in zip(broker.submit.call_args_list, contexts):
            self.assertIn(context, call.args[3][0]["text"])
        saved = client.get(f"/ask/api/threads/{thread}").json()["messages"]
        self.assertEqual([item["role"] for item in saved], ["user", "assistant"] * 2)

    def test_threads_are_owner_bound_and_forged_models_fail_closed(self):
        owner, other = self.browser(0), self.browser(1)
        thread = self.new_thread(owner, "kitchen")
        self.assertEqual(404, other.get(f"/ask/api/threads/{thread}").status_code)
        forged = owner.post(f"/ask/api/threads/{thread}/route", json={"provider": "fake", "model": "expensive-id"})
        self.assertEqual(409, forged.status_code)
        self.assertEqual([], self.calls)

    def test_unavailable_provider_fails_before_message_or_adapter(self):
        client = self.browser()
        thread = self.new_thread(client)
        failed = client.post(f"/ask/api/threads/{thread}/send", json={"text": "hello"})
        self.assertEqual(409, failed.status_code)
        self.assertEqual("unavailable", failed.json()["state"])
        self.assertEqual([], self.calls)
        self.assertEqual([], client.get(f"/ask/api/threads/{thread}").json()["messages"])
        token = set_current_user_id(self.users[0])
        try:
            turn = ThreadStore(self.db).recent_turns()[0]
        finally:
            reset_current_user_id(token)
        self.assertEqual("no_route", turn["outcome"])
        self.assertEqual("none", turn["route"])

    def test_history_is_bounded_and_source_capability_is_server_registered(self):
        token = set_current_user_id(self.users[0])
        try:
            store = ThreadStore(self.db)
            thread = store.create("general.ask", "studio", "/apps/issues")
            for index in range(70):
                store.add(thread["id"], "user", f"message {index}")
            self.assertEqual(60, len(store.messages(thread["id"])))
        finally:
            reset_current_user_id(token)
        client = self.browser()
        unknown = self.new_thread(client, "forged-development-label")
        self.assertEqual("general.ask", client.get(f"/ask/api/threads/{unknown}").json()["thread"]["capability"])

    def test_dock_open_no_longer_warms_a_paid_route(self):
        dock = (routes.Path(__file__).parents[1] / "core" / "shell" / "dock.html").read_text(encoding="utf-8")
        self.assertNotIn('fetch("/api/dieter/warm"', dock)
        self.assertIn('target.searchParams.set("surface", "dock")', dock)
        self.assertIn('target.searchParams.set("thread", thread)', dock)

    def test_dock_origin_is_preserved_in_metadata_only_turn_log(self):
        client = self.browser()
        made = client.post("/ask/api/threads", json={"source": "studio", "surface": "dock"})
        thread = made.json()["id"]
        self.choose_fake(client, thread)
        self.assertEqual(200, client.post(f"/ask/api/threads/{thread}/send", json={"text": "Hello"}).status_code)
        token = set_current_user_id(self.users[0])
        try:
            turn = ThreadStore(self.db).recent_turns()[0]
        finally:
            reset_current_user_id(token)
        self.assertEqual("dock", turn["surface"])
        self.assertEqual("studio", turn["source_app"])

    def test_included_route_is_visible_only_to_server_eligible_scopes(self):
        class Pilot:
            available = True

            def answer(self, user_id, thread, history):
                return {"text": "Included answer", "provider": "included", "model": "gpt-6-luna"}

        with mock.patch.object(routes, "_ask_included", Pilot()):
            client = self.browser()
            kitchen = self.new_thread(client, "kitchen")
            allowed = client.post(f"/ask/api/threads/{kitchen}/route",
                                  json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(200, allowed.status_code, allowed.text)
            sent = client.post(f"/ask/api/threads/{kitchen}/send", json={"text": "Help"})
            self.assertEqual("included_api", sent.json()["metadata"]["route"])
            studio = self.new_thread(client, "studio")
            forged = client.post(f"/ask/api/threads/{studio}/route",
                                 json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(409, forged.status_code)

    def test_new_eligible_thread_defaults_to_available_included_route(self):
        class Pilot:
            available = True

            def answer(self, user_id, thread, history):
                return {"text": "Included answer", "provider": "included", "model": "gpt-6-luna"}

        client = self.browser()
        with mock.patch.object(routes, "_ask_included", Pilot()):
            kitchen = self.new_thread(client, "kitchen")
            created = client.get(f"/ask/api/threads/{kitchen}").json()["thread"]
            self.assertEqual(("included", "gpt-6-luna"), (created["provider"], created["model"]))
            studio = self.new_thread(client, "studio")
            general = client.get(f"/ask/api/threads/{studio}").json()["thread"]
            self.assertEqual(("", ""), (general["provider"], general["model"]))

    def test_existing_thread_keeps_route_and_included_context_is_scope_bound(self):
        calls = []

        class Pilot:
            available = True

            def answer(self, user_id, thread, history):
                calls.append(history)
                return {"text": "Included answer", "provider": "included", "model": "gpt-6-luna"}

        client = self.browser()
        with mock.patch.object(routes, "_ask_included", Pilot()), \
             mock.patch.object(routes, "_ask_page_context", return_value="Authorized recipe") as context:
            kitchen = client.post("/ask/api/threads", json={
                "source": "kitchen", "source_path": "/apps/recipes/meals/12"
            }).json()["id"]
            sent = client.post(f"/ask/api/threads/{kitchen}/send", json={"text": "How long?"})
            self.assertEqual(200, sent.status_code, sent.text)
            self.assertIn("Authorized recipe", calls[0][0]["text"])
            context.assert_called_once()

            forged = client.post("/ask/api/threads", json={
                "source": "kitchen", "source_path": "/apps/issues/381"
            }).json()["id"]
            self.assertEqual(200, client.post(
                f"/ask/api/threads/{forged}/send", json={"text": "What is here?"}
            ).status_code)
            self.assertEqual("user", calls[1][0]["role"])
            self.assertEqual(1, context.call_count)

        token = set_current_user_id(self.users[0])
        try:
            old = ThreadStore(self.db).create("kitchen.assistance", "kitchen", "/apps/recipes", "fake", "fake-1")
        finally:
            reset_current_user_id(token)
        with mock.patch.object(routes, "_ask_included", Pilot()):
            unchanged = client.get(f"/ask/api/threads/{old['id']}").json()["thread"]
        self.assertEqual(("fake", "fake-1"), (unchanged["provider"], unchanged["model"]))

    def test_included_route_shows_model_allowances_reset_and_disabled_state(self):
        disabled = IncludedProvider(self.db)
        with mock.patch.object(routes, "_ask_included", disabled):
            page = self.browser().get("/ask?source=kitchen").text
        self.assertIn('id="ask-allowance"', page)
        self.assertIn("The included API pilot is disabled", page)
        self.assertIn('personal_remaining": "$0.05"', page)
        self.assertIn('aggregate_remaining": "$1.00"', page)
        self.assertIn('"models": ["gpt-6-luna"]', page)
        self.assertIn('aria-live="polite"', page)

    def test_allowance_view_covers_ready_near_exhausted_failure_and_uncertain(self):
        base = {"enabled": True, "available": True, "personal_remaining": 50_000,
                "aggregate_remaining": 1_000_000, "reset_at": "2027-01-01T00:00:00Z",
                "unknown_usage": False}
        self.assertEqual("ready", routes._included_allowance_view(base)["state"])
        self.assertEqual("near_limit", routes._included_allowance_view({**base, "personal_remaining": 5_000})["state"])
        self.assertEqual("exhausted", routes._included_allowance_view({**base, "personal_remaining": 0})["state"])
        self.assertEqual("unavailable", routes._included_allowance_view({**base, "available": False})["state"])
        self.assertEqual("uncertain", routes._included_allowance_view({**base, "unknown_usage": True})["state"])

    def test_existing_included_thread_is_refused_before_provider_call(self):
        client = self.browser()
        thread_id = self.new_thread(client, "kitchen")
        token = set_current_user_id(self.users[0])
        try:
            ThreadStore(self.db).update_route(thread_id, "included", "gpt-6-luna")
        finally:
            reset_current_user_id(token)
        disabled = IncludedProvider(
            self.db, client_factory=lambda: self.fail("included provider must not be called")
        )
        with mock.patch.object(routes, "_ask_included", disabled):
            with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "configured"}):
                sent = client.post(f"/ask/api/threads/{thread_id}/send", json={"text": "Help"})
        self.assertEqual(409, sent.status_code)
        self.assertEqual("unavailable", sent.json()["state"])
        self.assertIn("temporarily unavailable", sent.json()["error"])
        self.assertEqual([], client.get(f"/ask/api/threads/{thread_id}").json()["messages"])

    def test_preview_buffers_first_sentence_before_revealing(self):
        page = self.browser().get("/ask?source=studio").text
        self.assertIn("function readyToShow(text)", page)
        self.assertIn("clean.length >= 120", page)
        self.assertIn("revealed || readyToShow(text)", page)
        self.assertIn("revealed ? 250 : 400", page)
        self.assertIn("first_visible_ms", page)

    def test_studio_list_conversations_includes_only_admins_own_ask_threads(self):
        from apps.issues import connector as studio_connector
        from core import conversations as core_conversations

        self.db.connect().execute("UPDATE users SET role='admin' WHERE id=?", (self.users[0],))
        self.db.connect().commit()

        owner_client = self.browser(0)
        other_client = self.browser(1)
        owner_thread = self.new_thread(owner_client, "studio")
        self.choose_fake(owner_client, owner_thread)
        sent = owner_client.post(f"/ask/api/threads/{owner_thread}/send", json={"text": "Admin secret recipe check"})
        self.assertEqual(200, sent.status_code)
        turn_id = sent.json()["metadata"]["turn_id"]
        rendered = owner_client.post(
            f"/ask/api/threads/{owner_thread}/rendered",
            json={"turn_id": turn_id, "full_render_ms": 2450, "first_visible_ms": 1120},
        )
        self.assertEqual(200, rendered.status_code)
        self.assertTrue(rendered.json()["ok"])

        other_thread = self.new_thread(other_client, "kitchen")
        self.choose_fake(other_client, other_thread)
        self.assertEqual(
            200,
            other_client.post(f"/ask/api/threads/{other_thread}/send", json={"text": "Private friend question"}).status_code,
        )

        core_conversations.add(
            self.db,
            user_id=self.users[0],
            said="Popup latency probe",
            reply="Fast answer",
            answered_by="claude",
            page_url="/apps/recipes",
            latency_ms=842,
        )

        token = set_current_user_id(self.users[0])
        try:
            result = studio_connector.list_conversations({"limit": 10})
            filtered = studio_connector.list_conversations({"limit": 10, "contains": "secret recipe", "page": "/apps/issues"})
            missed = studio_connector.list_conversations({"limit": 10, "contains": "Private friend"})
        finally:
            reset_current_user_id(token)

        self.assertIn("conversations", result)
        probe = next(c for c in result["conversations"] if c["said"] == "Popup latency probe")
        self.assertEqual(842, probe["latency_ms"])
        ask_threads = result["ask_threads"]
        self.assertEqual([owner_thread], [t["id"] for t in ask_threads])
        self.assertEqual("Admin secret recipe check", ask_threads[0]["messages"][0]["text"])
        self.assertEqual("assistant", ask_threads[0]["messages"][1]["role"])
        self.assertIsNotNone(ask_threads[0]["latest_turn"])
        self.assertEqual("answered", ask_threads[0]["latest_turn"]["outcome"])
        self.assertEqual(2450, ask_threads[0]["latest_turn"]["full_render_ms"])
        self.assertEqual(1120, ask_threads[0]["latest_turn"]["stage_ms"]["first_visible_ms"])
        self.assertEqual([owner_thread], [t["id"] for t in filtered["ask_threads"]])
        self.assertEqual([], missed["ask_threads"])


if __name__ == "__main__":
    unittest.main()
