"""Push to his phone (core/notify/push.py), the hourly clock, and 'Ready to merge' (apps/issues/merges.py).
No real push service: a fake sender stands in."""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from apps.issues import merges
from core.notify import push
from core.notify.store import NotifyStore
from database import Database


def pem():
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def at(hour):
    """hour:15 tomorrow, his time (after anything posted now)."""
    from datetime import timedelta
    tomorrow = datetime.now(ZoneInfo("America/Phoenix")).date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, hour, 15, tzinfo=ZoneInfo("America/Phoenix")).timestamp()


SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "BPk", "auth": "xyz"}}


class PushTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "push.db"))
        self.db.init()
        self.notify = NotifyStore(self.db)
        self.sent, self.status = [], 201
        self.push = push.Push(self.db, self.notify, sender=lambda sub, payload: (self.sent.append(payload),
                                                                                 self.status)[1])
        key = mock.patch.dict(os.environ, {push.ENV: pem()})
        key.start()
        self.addCleanup(key.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_public_key_is_an_uncompressed_point(self):
        import base64
        raw = base64.urlsafe_b64decode(push.public_key() + "==")
        self.assertEqual((len(raw), raw[0]), (65, 4))

    def test_quiet_hours(self):
        self.assertTrue(push.quiet(at(21)))
        self.assertTrue(push.quiet(at(6)))
        self.assertFalse(push.quiet(at(7)))
        self.assertFalse(push.quiet(at(20)))

    def test_subscribe_send_and_forget_a_dead_phone(self):
        with self.assertRaises(ValueError):
            self.push.subscribe(1, {"endpoint": "http://insecure", "keys": {}})
        self.push.subscribe(1, SUB, "Pixel")
        self.push.subscribe(1, SUB, "Pixel")  # again: still one
        self.assertEqual(len(self.push.devices(1)), 1)
        self.assertEqual(self.push.send(1, "Hi", url="/x"), 1)
        self.assertIn('"url": "/x"', self.sent[0])
        self.assertEqual(self.push.send(2, "Not theirs"), 0)
        self.status = 410
        self.assertEqual(self.push.send(1, "Gone"), 0)
        self.assertEqual(self.push.devices(1), [])

    def test_due_pushes_wait_for_morning_and_go_once(self):
        self.push.subscribe(1, SUB)
        self.notify.post(1, "trainer", "recovery:1", "How are the legs?", push=True)
        self.notify.post(1, "trainer", "quiet", "No push")
        self.assertEqual(self.push.send_due(now=at(22)), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.push.send_due(now=at(8)), 1)
        self.assertEqual(self.push.send_due(now=at(9)), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("How are the legs?", self.sent[0])

    def test_studio_102_post_sends_push_inside_the_request(self):
        self.push.subscribe(1, SUB)
        self.notify.after_post = self.push.soon
        with mock.patch.object(push, "quiet", return_value=False):
            item_id = self.notify.post(1, "studio", "question:1", "Which one?", push=True)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNotNone(self.notify.item(1, "question:1")["pushed_at"])
        self.assertEqual(item_id, self.notify.item(1, "question:1")["id"])

    def test_studio_102_webpush_marks_interrupting_notifications_urgent(self):
        sent = mock.Mock(return_value=SimpleNamespace(status_code=201))
        vapid = SimpleNamespace(from_pem=mock.Mock(return_value="private-key"))
        modules = {
            "py_vapid": SimpleNamespace(Vapid=vapid),
            "pywebpush": SimpleNamespace(WebPushException=Exception, webpush=sent),
        }
        with mock.patch.dict(sys.modules, modules), mock.patch.object(push, "_pem", return_value="key"):
            self.assertEqual(push._webpush(SUB, "payload"), 201)
        self.assertEqual(sent.call_args.kwargs["headers"], {"Urgency": "high"})
        self.assertEqual(sent.call_args.kwargs["timeout"], 10)

    def test_an_item_done_before_morning_never_goes_out(self):
        self.push.subscribe(1, SUB)
        self.notify.post(1, "trainer", "recovery:2", "How are the legs?", push=True)
        self.notify.done(1, "recovery:2")
        self.assertEqual(self.push.send_due(now=at(8)), 0)

    def test_informational_push_is_rechecked_and_suppressed_at_delivery(self):
        self.push.subscribe(1, SUB)
        self.notify.post(1, "kitchen", "meal-plan:week", "Meals are ready", kind="meal-plan", push=True)
        self.assertEqual(self.push.send_due(now=at(8)), 0)
        self.assertEqual(self.sent, [])

    def test_no_key_no_push(self):
        self.push.subscribe(1, SUB)
        with mock.patch.dict(os.environ, {push.ENV: ""}):
            self.assertEqual(self.push.send(1, "Hi"), 0)
            self.assertEqual(self.push.send_due(now=at(9)), 0)

    def test_ready_to_merge_until_merged(self):
        merges.post(self.notify, 1, 101, "Push to your phone")
        item = self.notify.posted(1)[0]
        self.assertEqual((item["title"], item["url"], item["push"]), (
            "Ready to merge: Push to your phone", "https://github.com/DrEaston/agent_assistant/pull/101", 1))
        self.assertEqual(merges.watch(self.notify, 1, state=lambda n: "open"), 0)
        self.assertEqual(merges.watch(self.notify, 1, state=lambda n: "merged"), 1)
        self.assertEqual(self.notify.posted(1), [])

    def test_another_repos_pull_request_has_its_own_merge_item(self):
        merges.post(self.notify, 1, 2, "Finish the viewer", repo="Owner/viewer", project="Viewer")
        item = self.notify.posted(1)[0]
        self.assertEqual(item["key"], "merge:owner/viewer:2")
        self.assertEqual(item["url"], "/apps/issues/merges/2?repo=Owner%2Fviewer")
        self.assertIn("Viewer waits on this", item["body"])
        self.assertIn("No tests in this repo", item["body"])


class PushPageTests(unittest.TestCase):
    """Through the app: the service worker, the manifest, the clock's token, turning push on, a test push."""

    @classmethod
    def setUpClass(cls):
        import secrets
        import uuid
        import warnings
        from datetime import timedelta

        from fastapi.testclient import TestClient

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api
        cls.anon = TestClient(api.app)
        user_id = api.db.create_user(f"push-{uuid.uuid4().hex[:8]}@example.com", "Pusher", "x", "member")
        conn = api.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
        conn.commit()
        session = secrets.token_urlsafe(16)
        api.db.create_session(user_id, api.hash_session_token(session),
                              (datetime.utcnow() + timedelta(days=1)).isoformat())
        cls.client = TestClient(api.app)
        cls.client.cookies.set(api.SESSION_COOKIE_NAME, session)
        cls.user_id = user_id

    def test_public_files(self):
        sw = self.anon.get("/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("showNotification", sw.text)
        # Open the target first with the tap's permission; focusing an old tab first left Chrome on the old page.
        click = sw.text[sw.text.index('"notificationclick"'):]
        self.assertIn("c.url === target", click)
        self.assertLess(click.index("self.clients.openWindow(target)"), click.index("c.navigate(target)"))
        self.assertNotIn("w.focus()", click)
        self.assertIn("if (opened) return opened", click)
        self.assertIn("new URL((event.notification.data", click)
        self.assertIn("self.location.origin", click)
        self.assertEqual(self.anon.get("/manifest.webmanifest").json()["start_url"], "/")

    def test_studio_101_notification_click_recovers_from_focus_rejection(self):
        """A found client cannot strand a click when focus rejects."""
        click = self.anon.get("/sw.js").text.split('"notificationclick"', 1)[1]
        self.assertLess(click.index("same.focus()"), click.index("self.clients.openWindow(target)"))
        self.assertIn("rejected or stalled focus", click)

    def test_studio_134_notification_click_times_out_stalled_focus(self):
        """A focus promise that never settles cannot strand the notification click."""
        click = self.anon.get("/sw.js").text.split('"notificationclick"', 1)[1]
        focus_fallback = click[:click.index("self.clients.openWindow(target)")]
        self.assertIn("Promise.race", focus_fallback)
        self.assertIn("same.focus()", focus_fallback)
        self.assertIn("setTimeout", focus_fallback)
        self.assertIn('new Error("focus timeout")', focus_fallback)
        self.assertIn("1500", focus_fallback)
        self.assertIn("new URL((event.notification.data", click)
        self.assertIn("self.location.origin", click)

    def test_studio_135_recovered_health_incident_keeps_click_fallback(self):
        """The recovered #101 health incident stays protected by the same fallback."""
        self.test_studio_101_notification_click_recovers_from_focus_rejection()

    def test_studio_106_notification_click_resolves_urls_on_the_origin(self):
        """Relative notification destinations resolve against Dieter's origin."""
        click = self.anon.get("/sw.js").text.split('"notificationclick"', 1)[1]
        self.assertIn("new URL((event.notification.data", click)
        self.assertIn("self.location.origin", click)

    def test_the_clock_needs_its_token(self):
        self.assertEqual(self.anon.post("/cron/notify-tick").status_code, 401)
        with mock.patch.dict(os.environ, {"DIETER_CRON_TOKEN": "t0ken"}):
            self.assertEqual(self.anon.post("/cron/notify-tick", headers={"X-Dieter-Cron": "nope"}).status_code, 401)
            ok = self.anon.post("/cron/notify-tick", headers={"X-Dieter-Cron": "t0ken"})
        self.assertEqual(ok.status_code, 200)
        self.assertIn("pushed", ok.json())

    def test_turn_push_on_and_send_a_test(self):
        sent = []
        pusher = self.api.notify_routes.push()
        with mock.patch.dict(os.environ, {push.ENV: pem()}), \
                mock.patch.object(pusher, "sender", lambda sub, payload: (sent.append(payload), 201)[1]):
            self.assertEqual(len(self.client.get("/notifications/api/push-key").json()["public_key"]), 87)
            self.assertIn("Turn on for this phone", self.client.get("/notifications").text)
            self.assertEqual(self.client.post("/notifications/api/subscribe", json={"subscription": {"x": 1}})
                             .status_code, 400)
            self.client.post("/notifications/api/subscribe", json={"subscription": SUB, "device": "Pixel"})
            self.assertEqual(self.client.post("/notifications/api/test").json()["sent"], 1)
        self.assertIn("Notifications are on", sent[0])
        with mock.patch.dict(os.environ, {push.ENV: ""}):
            self.assertEqual(self.client.get("/notifications/api/push-key").status_code, 404)
            self.assertIn("isn't set up", self.client.get("/notifications").text)
        self.client.post("/notifications/api/unsubscribe", json={"endpoint": SUB["endpoint"]})
        self.assertEqual(pusher.devices(self.user_id), [])


if __name__ == "__main__":
    unittest.main()
