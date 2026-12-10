import os
import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from unittest import mock

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.assistant import calendar
from database import reset_current_user_id, set_current_user_id


class AssistantCalendarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.user_id = cls.db.create_user(f"calendar-{uuid.uuid4().hex[:8]}@example.com", "Calendar User", "x", "member")
        cls.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (cls.user_id,)); cls.db._commit()

    def setUp(self):
        self.token = set_current_user_id(self.user_id)
        self.client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.user_id, self.api.hash_session_token(session), (datetime.utcnow()+timedelta(days=1)).isoformat())
        self.client.cookies.set(self.api.SESSION_COOKIE_NAME, session)

    def tearDown(self):
        calendar.Store(self.db, Fernet.generate_key().decode()).disconnect(self.user_id)
        reset_current_user_id(self.token)

    def test_state_is_user_bound_and_expires(self):
        state = calendar.oauth_state(12, "secret", now=1000)
        self.assertTrue(calendar.check_oauth_state(state, 12, "secret", now=1500))
        self.assertFalse(calendar.check_oauth_state(state, 13, "secret", now=1500))
        self.assertFalse(calendar.check_oauth_state(state, 12, "secret", now=1700))

    def test_refresh_token_is_encrypted_and_isolated(self):
        key = Fernet.generate_key().decode(); store = calendar.Store(self.db, key)
        store.save(self.user_id, "private-refresh", calendar.SCOPES, "dieter-calendar")
        raw = self.db.connect().execute("SELECT encrypted_refresh_token FROM assistant_google_calendar_connections WHERE user_id=?", (self.user_id,)).fetchone()[0]
        self.assertNotIn("private-refresh", raw)
        self.assertEqual(store.refresh_token(self.user_id), "private-refresh")
        self.assertEqual(store.refresh_token(self.user_id + 1), "")

    def test_time_block_stores_explicit_phoenix_range(self):
        response = self.client.post("/scheduler/create", data={"title":"Workout","scheduled_for":"2027-01-12","start_time":"08:30","duration":"90"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        row = next(dict(r) for r in self.db.get_scheduler_items(limit=100) if r["title"] == "Workout")
        self.assertEqual((row["starts_at"], row["ends_at"], row["time_zone"]), ("2027-01-12T08:30", "2027-01-12T10:00", "America/Phoenix"))
        page = self.client.get("/apps/assistant").text
        self.assertIn("8:30 AM–10:00 AM", page)

    def test_connect_requests_only_calendar_scopes_and_creates_dieter_calendar(self):
        key = Fernet.generate_key().decode()
        env = {"DIETER_GOOGLE_CALENDAR_CLIENT_ID":"client","DIETER_GOOGLE_CALENDAR_CLIENT_SECRET":"secret", "DIETER_GOOGLE_CALENDAR_KEY":key, "SECRET_KEY":"state-secret"}
        with mock.patch.dict(os.environ, env), mock.patch.object(calendar.GoogleClient, "exchange", return_value={"access_token":"access","refresh_token":"refresh","scope":" ".join(calendar.SCOPES)}), mock.patch.object(calendar.GoogleClient, "create_calendar", return_value={"id":"made-by-dieter"}):
            connect = self.client.get("/apps/assistant/google-calendar/connect", follow_redirects=False)
            self.assertEqual(connect.status_code, 303)
            self.assertIn("calendar.app.created", connect.headers["location"])
            self.assertNotIn("gmail", connect.headers["location"].lower())
            state = calendar.oauth_state(self.user_id, "state-secret")
            callback = self.client.get(f"/apps/assistant/google-calendar/callback?code=ok&state={state}", follow_redirects=False)
            self.assertEqual(callback.status_code, 303)
            self.assertEqual(calendar.Store(self.db, key).status(self.user_id)["calendar_id"], "made-by-dieter")

    def _connected_sync(self, client):
        key = Fernet.generate_key().decode()
        calendar.Store(self.db, key).save(self.user_id, "refresh", calendar.SCOPES, "dieter-calendar")
        return calendar.Sync(self.db, client=client, key=key, client_id="client", client_secret="secret")

    def test_studio_097_sync_creates_updates_and_deletes_only_tagged_event(self):
        item_id = self.db.add_scheduler_item("Workout", starts_at="2027-01-12T08:30", ends_at="2027-01-12T09:30")
        item = dict(self.db.get_scheduler_item(item_id))
        client = mock.Mock()
        client.refresh.return_value = {"access_token": "access"}
        client.create_event.return_value = {"id": "event-1", "etag": "v1"}
        sync = self._connected_sync(client)
        self.assertTrue(sync.sync(item, self.user_id))
        payload = client.create_event.call_args.args[2]
        self.assertEqual(payload["id"], sync._event_id(self.user_id, item_id))
        self.assertEqual(payload["extendedProperties"]["private"], {"dieter_scheduler_id": str(item_id), "dieter_schema_version": "1"})

        client.get_event.return_value = payload
        client.update_event.return_value = {"id": "event-1", "etag": "v2"}
        item["title"] = "Long workout"
        self.assertTrue(sync.sync(item, self.user_id))
        client.update_event.assert_called_once()
        self.assertTrue(sync.delete(item_id, self.user_id))
        client.delete_event.assert_called_once_with("dieter-calendar", "event-1", "access")
        self.assertIsNone(sync.store.mapping(item_id, self.user_id))

    def test_sync_keeps_pending_on_network_failure_and_retries_without_duplicate(self):
        item_id = self.db.add_scheduler_item("Workout", starts_at="2027-01-12T08:30", ends_at="2027-01-12T09:30")
        item = dict(self.db.get_scheduler_item(item_id)); client = mock.Mock()
        client.refresh.return_value = {"access_token": "access"}
        client.create_event.side_effect = calendar.CalendarError("offline")
        sync = self._connected_sync(client)
        self.assertFalse(sync.sync(item, self.user_id))
        self.assertEqual(sync.store.mapping(item_id, self.user_id)["sync_status"], "pending")
        client.create_event.side_effect = None; client.create_event.return_value = {"id":"event-1"}
        self.assertTrue(sync.sync(item, self.user_id))
        self.assertEqual(sync.store.mapping(item_id, self.user_id)["sync_status"], "synced")

    def test_retry_after_remote_create_uses_same_event_instead_of_duplicating(self):
        item_id = self.db.add_scheduler_item("Workout", starts_at="2027-01-12T08:30", ends_at="2027-01-12T09:30")
        item = dict(self.db.get_scheduler_item(item_id)); client = mock.Mock()
        client.refresh.return_value = {"access_token":"access"}
        client.create_event.side_effect = calendar.CalendarHTTPError(409)
        sync = self._connected_sync(client)
        existing = sync._payload(item); existing["id"] = sync._event_id(self.user_id, item_id)
        client.get_event.return_value = existing
        self.assertTrue(sync.sync(item, self.user_id))
        self.assertEqual(sync.store.mapping(item_id, self.user_id)["google_event_id"], existing["id"])

    def test_sync_refuses_to_change_event_when_private_marker_is_missing(self):
        item_id = self.db.add_scheduler_item("Workout", starts_at="2027-01-12T08:30", ends_at="2027-01-12T09:30")
        item = dict(self.db.get_scheduler_item(item_id)); client = mock.Mock()
        client.refresh.return_value = {"access_token": "access"}; client.create_event.return_value = {"id":"event-1"}
        sync = self._connected_sync(client); self.assertTrue(sync.sync(item, self.user_id))
        client.get_event.return_value = {"id":"event-1", "extendedProperties":{"private":{}}}
        self.assertFalse(sync.sync(item, self.user_id))
        client.update_event.assert_not_called()
        self.assertEqual(sync.store.status(self.user_id)["needs_attention"], True)

    def test_conflicts_are_bounded_paginated_reduced_and_exclude_dieter_calendar(self):
        client = mock.Mock(); client.refresh.return_value = {"access_token":"access"}
        client.calendar_list.side_effect = [
            {"items":[{"id":"dieter-calendar"},{"id":"personal"}], "nextPageToken":"more"},
            {"items":[{"id":"work"}]},
        ]
        client.events.side_effect = [
            {"items":[{"summary":"Private title", "start":{"dateTime":"2027-01-12T10:45:00-05:00"}, "end":{"dateTime":"2027-01-12T11:15:00-05:00"}}], "nextPageToken":"events-more"},
            {"items":[]},
            {"items":[{"start":{"date":"2027-01-12"}, "end":{"date":"2027-01-13"}}]},
        ]
        sync = self._connected_sync(client)
        busy = sync.conflicts("2027-01-12T08:30", "2027-01-12T09:30", self.user_id)
        self.assertEqual(len(busy), 2)
        self.assertNotIn("Private title", repr(busy))
        self.assertEqual([call.args[0] for call in client.events.call_args_list], ["personal", "personal", "work"])

    def test_conflict_warns_before_save_and_can_be_confirmed(self):
        data = {"title":"Conflict check block","scheduled_for":"2027-01-12","start_time":"08:30","duration":"60"}
        with mock.patch.object(calendar.Sync, "conflicts", return_value=[{"start":"2027-01-12T08:45","end":"2027-01-12T09:00"}]):
            warning = self.client.post("/scheduler/create", data=data)
        self.assertEqual(warning.status_code, 200)
        self.assertIn("overlaps another calendar event", warning.text)
        self.assertFalse(any(r["title"] == "Conflict check block" for r in self.db.get_scheduler_items(limit=100)))
        saved = self.client.post("/scheduler/create", data={**data, "allow_conflict":"true"}, follow_redirects=False)
        self.assertEqual(saved.status_code, 303)
        self.assertTrue(any(r["title"] == "Conflict check block" for r in self.db.get_scheduler_items(limit=100)))


if __name__ == "__main__": unittest.main()
