"""The main app on Cloud Run: load on first request, batch backups, and flush pending changes at shutdown."""

import os
import unittest
import warnings
from unittest import mock

from fastapi.testclient import TestClient

from apps.assistant import routes as assistant_routes
from core import internal
from core.chat import builds as chat_builds, routes as chat_routes
from cloud_persistence import CloudStoragePersistence

KEY = "test-internal-key-0123456789"


class FakeStorage:
    def __init__(self, fail=False, due=False):
        self.enabled, self.fail, self.pending, self.due, self.events = True, fail, False, due, []

    def restore_database(self):
        self.events.append("restore")
        if self.fail:
            raise RuntimeError("storage unreachable")
        return True

    def schedule_backup(self):
        self.pending = True

    def save_pending(self):
        if self.pending:
            self.pending = False
            self.events.append("save")

    def run_if_due(self):
        self.events.append("due")
        if self.pending and self.due:
            self.pending = False
            self.events.append("save")
            return True
        return False

    def seed_if_empty(self):
        return False

    def flush(self):
        self.events.append("flush")


class MainDatabaseReadyTests(unittest.TestCase):
    def setUp(self):
        self.saved_key = os.environ.get("DIETER_INTERNAL_KEY")
        self.saved_assistant_db = assistant_routes._state.get("db")
        os.environ["DIETER_INTERNAL_KEY"] = KEY
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        self.api = api
        self.saved = (api.cloud_persistence, api._db_ready["done"], api.db.after_commit)
        self.client = TestClient(api.app)

    def tearDown(self):
        self.api.cloud_persistence, self.api._db_ready["done"], self.api.db.after_commit = self.saved
        assistant_routes._state["db"] = self.saved_assistant_db
        if self.saved_key is None:
            os.environ.pop("DIETER_INTERNAL_KEY", None)
        else:
            os.environ["DIETER_INTERNAL_KEY"] = self.saved_key

    def cloud(self, storage):
        self.api.cloud_persistence = storage
        self.api._db_ready["done"] = False  # as if this instance just started on Cloud Run
        return storage

    def test_loads_on_first_request_and_saves_changed_database(self):
        storage = self.cloud(FakeStorage())
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(storage.events, ["restore", "due"])
        self.assertIs(self.api.db.after_commit.__self__, storage)  # changes are tracked for upload
        self.client.get("/login")
        self.assertEqual(storage.events.count("restore"), 1)  # once per instance
        email = "persist@example.com"
        row = self.api.db.get_user_by_email(email)
        user_id = row["id"] if row else self.api.db.create_user(email, "Persist", "x", "member")
        storage.events.clear()
        r = self.client.post("/internal/kitchen/lists", headers={internal.HEADER: internal.sign({"id": user_id})},
                             json={"title": "Persist", "lines": ["milk"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(storage.events, ["due", "save"])
        self.assertFalse(storage.pending)  # safe for a replacement revision to restore immediately

    def test_studio_266_runner_checkins_use_the_rate_limited_backup(self):
        storage = self.cloud(FakeStorage())
        storage.pending = True  # a previous runner poll changed its heartbeat bookkeeping
        with mock.patch.object(chat_builds, "token_ok", return_value=True), \
                mock.patch.object(chat_routes, "builds") as builds:
            builds.return_value.runner_work.return_value = {"build": None}
            response = self.client.post("/chat/api/runners/codex/claim", json={})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("save", storage.events)
        self.assertTrue(storage.pending)

    def test_studio_304_get_never_flushes_an_unrelated_pending_backup(self):
        storage = self.cloud(FakeStorage())
        storage.pending = True
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(storage.events, ["restore", "due"])
        self.assertTrue(storage.pending)

        storage.due = True
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(storage.events[-2:], ["due", "save"])
        self.assertFalse(storage.pending)

    def test_studio_304_build_progress_defers_but_finish_flushes(self):
        storage = self.cloud(FakeStorage())
        fake_builds = mock.Mock()
        fake_builds.fence.return_value = ""
        fake_builds._row.return_value = {"model": "codex", "builder_lane": "codex"}
        fake_builds.update.return_value = {"user_id": 1, "status": "working"}
        with mock.patch.object(chat_builds, "token_ok", return_value=True), \
                mock.patch.object(chat_routes, "builds", return_value=fake_builds):
            storage.pending = True
            response = self.client.post("/chat/api/builds/1", json={"progress": "working"})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(storage.pending)
            self.assertNotIn("save", storage.events)

            response = self.client.post("/chat/api/runners/codex/finish/1", json={})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(storage.pending)
            self.assertIn("save", storage.events)

    def test_studio_304_deferred_commit_cannot_take_the_immediate_upload_path(self):
        storage = CloudStoragePersistence("bucket", "test.db", ".")
        token = storage.set_deferred(True)
        try:
            with mock.patch.object(storage, "backup_database", return_value=True) as backup, \
                    mock.patch("cloud_persistence.threading.Timer"):
                storage.schedule_backup()
                backup.assert_not_called()
                self.assertIsNotNone(storage._pending_since)
        finally:
            storage.reset_deferred(token)
        self.assertTrue(storage.save_pending())

    def test_a_failed_load_answers_try_again_and_never_uploads(self):
        storage = self.cloud(FakeStorage(fail=True))
        r = self.client.get("/login")
        self.assertEqual(r.status_code, 503)
        self.assertFalse(self.api._db_ready["done"])
        self.api.flush_cloud_backup_on_shutdown()
        self.assertNotIn("flush", storage.events)
        storage.fail = False
        self.assertEqual(self.client.get("/login").status_code, 200)  # the next request tries again

    def test_stopping_the_app_uploads_a_final_backup(self):
        storage = self.cloud(FakeStorage())
        with TestClient(self.api.app) as client:  # leaving the block stops the app, as Cloud Run does
            self.assertEqual(client.get("/login").status_code, 200)
            self.assertNotIn("flush", storage.events)
        self.assertIn("flush", storage.events)

    def test_companion_and_ask_telemetry_defer_cloud_uploads(self):
        for path in (
            "/ask/api/companion/wait",
            "/ask/api/companion/claim",
            "/ask/api/companion/heartbeat",
            "/ask/api/companion/job-123/complete",
            "/ask/api/threads/t-1/rendered",
            "/ask/api/threads/t-1/route",
            "/ask/api/threads/t-1/cancel",
        ):
            self.assertTrue(self.api._defer_cloud_upload("POST", path), path)
            self.assertFalse(self.api._async_cloud_upload("POST", path), path)

    def test_chat_send_routes_upload_asynchronously_without_blocking(self):
        import threading

        for path in (
            "/api/dieter/action",
            "/ask/api/threads",
            "/ask/api/threads/t-1/send",
            "/chat/api/42/send",
        ):
            self.assertFalse(self.api._defer_cloud_upload("POST", path), path)
            self.assertTrue(self.api._async_cloud_upload("POST", path), path)
        self.assertFalse(self.api._async_cloud_upload("POST", "/internal/kitchen/lists"))

        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        class BlockingStorage(FakeStorage):
            def save_pending(self):
                started.set()
                release.wait(timeout=2)
                super().save_pending()
                finished.set()

        storage = self.cloud(BlockingStorage())
        storage.pending = True
        self.api._save_changes(changes_before=0, defer_upload=False, async_upload=True)
        self.assertTrue(started.wait(timeout=1))
        self.assertFalse(finished.is_set())
        release.set()
        self.assertTrue(finished.wait(timeout=1))
        self.assertIn("save", storage.events)

    def test_companion_device_token_last_used_is_throttled(self):
        import uuid
        from apps.assistant.repos import Repos
        from database import reset_current_user_id, set_current_user_id

        email = f"throttle-{uuid.uuid4().hex[:8]}@example.com"
        user_id = self.api.db.create_user(email, "Throttle", "x", "member")
        self.api.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
        self.api.db.connect().commit()
        ctx = set_current_user_id(user_id)
        try:
            repos = Repos(self.api.db)
            token = repos.create_token("companion")
        finally:
            reset_current_user_id(ctx)

        self.assertIsNotNone(repos.connector_user(token))
        changes_after_first = self.api.db.connect().total_changes
        self.assertIsNotNone(repos.connector_user(token))
        self.assertEqual(changes_after_first, self.api.db.connect().total_changes)

    def test_dieter_action_qa_uses_async_backup_but_mutating_tool_flushes_synchronously(self):
        import secrets
        import uuid
        from datetime import datetime, timedelta

        storage = self.cloud(FakeStorage())
        email = f"chat-sync-{uuid.uuid4().hex[:8]}@example.com"
        user_id = self.api.db.create_user(email, "ChatSync", "x", "admin")
        self.api.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
        self.api.db.connect().commit()
        session = secrets.token_urlsafe(16)
        self.api.db.create_session(
            user_id,
            self.api.hash_session_token(session),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client = TestClient(self.api.app)
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)

        # 1. Pure Q&A: background upload, no synchronous save blocking the response.
        storage.events.clear()
        with mock.patch.object(self.api, "dieter_chat_handles", return_value=True), \
                mock.patch.object(self.api.dieter_chat, "answer",
                                  return_value={"reply": "About 0.75 g.", "do": [], "mutated": False}), \
                mock.patch.object(self.api, "_save_pending_in_background") as bg_save:
            resp = client.post("/api/dieter/action", json={"content": "grams in 1/8 tsp salt?", "page_url": "/apps/recipes"})
        self.assertEqual(200, resp.status_code, resp.text)
        bg_save.assert_called_once()
        self.assertNotIn("save", storage.events)

        # 2. Mutating tool call: escalates to synchronous GCS backup before responding.
        storage.events.clear()
        storage.pending = True
        with mock.patch.object(self.api, "dieter_chat_handles", return_value=True), \
                mock.patch.object(self.api.dieter_chat, "answer",
                                  return_value={"reply": "Saved your run note.", "do": [], "mutated": True}), \
                mock.patch.object(self.api, "_save_pending_in_background") as bg_save:
            resp = client.post("/api/dieter/action", json={"content": "save my recovery note", "page_url": "/apps/trainer"})
        self.assertEqual(200, resp.status_code, resp.text)
        bg_save.assert_not_called()
        self.assertIn("save", storage.events)
        self.assertFalse(storage.pending)

    def test_chat_answer_tracks_mutated_flag_from_tool_read_only_hint(self):
        from types import SimpleNamespace
        from core.connector import chat as dieter_chat
        from core.connector.tools import Tool, ToolSet

        toolset = ToolSet("demo", [
            Tool("demo_read", "Read", "Read only", lambda args: {"ok": True}, {}, read_only=True),
            Tool("demo_write", "Write", "Mutates data", lambda args: {"saved": True}, {}, read_only=False),
        ])
        setup = dieter_chat.ChatSetup(toolsets=[toolset], page_lists=[])

        def run_with_tool(tool_name):
            step = {"i": 0}
            def fake_model(system, messages, tools, effort, max_tokens=None, model=None, feature_key=None):
                step["i"] += 1
                if step["i"] == 1:
                    return SimpleNamespace(
                        stop_reason="tool_use",
                        content=[SimpleNamespace(type="tool_use", id="t1", name=tool_name, input={})],
                    )
                return SimpleNamespace(
                    stop_reason="end_turn",
                    content=[SimpleNamespace(type="text", text="Done.")],
                )
            return dieter_chat.answer(setup, "go", model_call=fake_model)

        self.assertFalse(run_with_tool("demo_read")["mutated"])
        self.assertTrue(run_with_tool("demo_write")["mutated"])


if __name__ == "__main__":
    unittest.main()
