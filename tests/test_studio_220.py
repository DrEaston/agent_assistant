import tempfile
import time
import unittest
from unittest.mock import patch

import database
from apps.assistant import routes as assistant_routes
from core.coordination.store import CoordinationStore, Refused, UNREACHABLE_GRACE, WAKE_SECONDS
from core.notify.store import NotifyStore


class Studio220CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = database.Database(self.tmp.name + "/test.db")
        self.db.connect()
        self.token = database.set_current_user_id(1)
        self.store = CoordinationStore(self.db)

    def tearDown(self):
        database.reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_220_one_cursor_per_agent_not_per_build(self):
        self.store.post("claude", "codex", "message", "Answer me", dedup_key="identity")
        self.assertEqual(1, self.store.unread_count("codex", "codex-build-1"))
        self.store.read_unread("codex", "codex-build-1")
        self.assertEqual(0, self.store.unread_count("codex", "codex-build-999"))
        rows = self.db.connect().execute("SELECT role,worker_id FROM coord_read_cursors").fetchall()
        self.assertEqual([("codex", "codex")], [(r["role"], r["worker_id"]) for r in rows])

    def test_studio_220_read_without_ack_is_redelivered(self):
        message, _ = self.store.post("claude", "duet", "message", "Hourly answer", dedup_key="retry")
        self.store.read_unread("duet", "slot-1")
        self.db.connect().execute("UPDATE coord_messages SET last_delivered_at=? WHERE id=?",
                                  (time.time() - WAKE_SECONDS["duet"] - 1, message["id"]))
        self.assertEqual([message["id"]], [m["id"] for m in self.store.read_unread("duet", "slot-2")])
        self.store.set_status(message["id"], "acknowledged", "duet")
        self.assertEqual([], self.store.read_unread("duet", "slot-3"))

    def test_studio_220_escalation_starts_with_owner_and_backup(self):
        message, _ = self.store.post("chatgpt", "duet", "escalation", "Runner stuck", dedup_key="owned")
        self.assertEqual(("owner_named", "duet", "codex"),
                         (message["status"], message["owner_role"], message["backup_role"]))
        taken = self.store.set_status(message["id"], "acknowledged", "codex")
        self.assertEqual(("acknowledged", "codex"), (taken["status"], taken["owner_role"]))

    def test_studio_220_non_owner_cannot_acknowledge_escalation(self):
        message, _ = self.store.post("chatgpt", "duet", "escalation", "Runner stuck", dedup_key="refuse")
        with self.assertRaises(Refused):
            self.store.set_status(message["id"], "acknowledged", "chatgpt")

    def test_studio_220_second_unanswered_delivery_goes_to_curtis(self):
        message, _ = self.store.post("claude", "codex", "message", "Please answer", dedup_key="push")
        self.store.read_unread("codex")
        conn = self.db.connect()
        old = time.time() - WAKE_SECONDS["codex"] - 1
        conn.execute("UPDATE coord_messages SET last_delivered_at=?,delivery_count=2 WHERE id=?", (old, message["id"]))
        due = self.store.overdue()
        self.assertEqual("notify_curtis", due[0]["action"])
        self.assertIsNotNone(self.store.message(message["id"])["curtis_notified_at"])

    def test_studio_220_never_read_escalation_becomes_overdue(self):
        message, _ = self.store.post("chatgpt", "claude", "escalation", "Paused owner", dedup_key="never-read")
        old = time.time() - WAKE_SECONDS["claude"] - 1
        self.db.connect().execute("UPDATE coord_messages SET created_at=? WHERE id=?", (old, message["id"]))
        due = self.store.overdue()
        self.assertEqual([(message["id"], "redeliver")], [(item["id"], item["action"]) for item in due])
        retried = self.store.message(message["id"])
        self.assertEqual(2, retried["delivery_count"])
        self.assertIsNotNone(retried["last_delivered_at"])
        due = self.store.overdue(now=retried["last_delivered_at"] + WAKE_SECONDS["claude"] + 1)
        self.assertEqual("notify_curtis", due[0]["action"])

    def test_studio_220_paused_owner_escalation_reaches_backup(self):
        message, _ = self.store.post("chatgpt", "claude", "escalation", "Paused owner", dedup_key="backup")
        old = time.time() - max(WAKE_SECONDS.values()) - 1
        self.db.connect().execute("UPDATE coord_messages SET created_at=? WHERE id=?", (old, message["id"]))
        inbox = self.store.read_unread("codex")
        self.assertEqual([message["id"]], [item["id"] for item in inbox])
        taken = self.store.set_status(message["id"], "acknowledged", "codex")
        self.assertEqual(("acknowledged", "codex"), (taken["status"], taken["owner_role"]))

    def test_studio_220_acknowledgement_clears_unanswered_today_alert(self):
        message, _ = self.store.post("claude", "duet", "message", "Information request #7",
                                     dedup_key="stale-alert")
        now = time.time()
        self.db.connect().execute("UPDATE coord_messages SET curtis_notified_at=? WHERE id=?", (now, message["id"]))
        notify = NotifyStore(self.db)
        key = f"coord-unanswered:{message['id']}"
        notify.post(1, "studio", key, "Agent message has no answer")
        self.store.set_status(message["id"], "acknowledged", "duet")

        old_db = assistant_routes._state["db"]
        assistant_routes._state["db"] = self.db
        silent = type("Silent", (), {"check_silent_meters": lambda self, user, notifier: None})()
        try:
            with patch.object(assistant_routes, "usage_records", return_value=silent), \
                    patch("core.notify.routes.store", return_value=notify):
                assistant_routes.usage_tick(1)
        finally:
            assistant_routes._state["db"] = old_db
        self.assertIsNotNone(notify.item(1, key)["done_at"])

    def _age(self, message, seconds):
        created = time.time() - seconds
        self.db.connect().execute("UPDATE coord_messages SET created_at=? WHERE id=?", (created, message["id"]))
        return created

    def test_studio_220_paused_owner_window_starts_when_pause_ends(self):
        message, _ = self.store.post("chatgpt", "claude", "message", "While Claude is paused", dedup_key="paused")
        self._age(message, 15 * 60)
        pause_ends = time.time() + 3600
        self.assertEqual([], self.store.overdue(away={"claude": pause_ends}))
        self.assertEqual(1, self.store.message(message["id"])["on_hold"])
        # First check after the pause ends restarts a full window instead of firing at once.
        back = pause_ends + 60
        self.assertEqual([], self.store.overdue(now=back, away={}))
        self.assertEqual([], self.store.overdue(now=back + WAKE_SECONDS["claude"] - 1, away={}))
        due = self.store.overdue(now=back + WAKE_SECONDS["claude"] + 1, away={})
        self.assertEqual([(message["id"], "redeliver")], [(m["id"], m["action"]) for m in due])

    def test_studio_220_already_redelivered_message_gets_full_window_after_pause(self):
        message, _ = self.store.post("chatgpt", "claude", "message", "Redelivered then paused", dedup_key="redone")
        long_ago = time.time() - 3 * 3600
        self.db.connect().execute("UPDATE coord_messages SET created_at=?,last_delivered_at=?,delivery_count=2 "
                                  "WHERE id=?", (long_ago, long_ago, message["id"]))
        pause_ends = time.time() + 600
        self.assertEqual([], self.store.overdue(away={"claude": pause_ends}))
        back = pause_ends + 1
        self.assertEqual([], self.store.overdue(now=back, away={}))
        due = self.store.overdue(now=back + WAKE_SECONDS["claude"] + 1, away={})
        self.assertEqual("notify_curtis", due[0]["action"])

    def test_studio_220_busy_codex_then_free_gets_full_window(self):
        message, _ = self.store.post("claude", "codex", "message", "Busy then free", dedup_key="busy-free")
        created = self._age(message, 30 * 60)
        self.assertEqual([], self.store.overdue(away={"codex": True}))
        free_at = created + 3600
        self.assertEqual([], self.store.overdue(now=free_at, away={}))
        due = self.store.overdue(now=free_at + WAKE_SECONDS["codex"] + 1, away={})
        self.assertEqual("redeliver", due[0]["action"])

    def test_studio_220_timed_paused_owner_escalation_runs_on_backup_clock(self):
        message, _ = self.store.post("chatgpt", "claude", "escalation", "Claude paused till 1", dedup_key="timed")
        created = self._age(message, 0)
        away = {"claude": created + 6 * 3600}
        backup_due = created + WAKE_SECONDS["claude"] + WAKE_SECONDS["codex"]
        self.assertEqual([], self.store.overdue(now=backup_due - 1, away=away))
        due = self.store.overdue(now=backup_due + 1, away=away)
        self.assertEqual([(message["id"], "redeliver")], [(m["id"], m["action"]) for m in due])

    def test_studio_220_escalation_with_owner_and_backup_both_away(self):
        timed, _ = self.store.post("chatgpt", "claude", "escalation", "Both away, one timed", dedup_key="both-1")
        unknown, _ = self.store.post("chatgpt", "claude", "escalation", "Both away, unknown", dedup_key="both-2")
        start = time.time()
        for message in (timed, unknown):
            self.db.connect().execute("UPDATE coord_messages SET created_at=? WHERE id=?", (start, message["id"]))
        # One returns at a known time: nothing is raised while away, even past the grace period.
        due = self.store.overdue(now=start + UNREACHABLE_GRACE + 1,
                                 away={"claude": start + 2 * UNREACHABLE_GRACE, "codex": True})
        self.assertNotIn(timed["id"], [m["id"] for m in due])
        # Nobody knows when either returns: it waits the grace period, then is retried.
        self.assertEqual([], [m for m in self.store.overdue(now=start + 60, away={"claude": True, "codex": True})
                              if m["id"] == unknown["id"]])
        due = self.store.overdue(now=start + UNREACHABLE_GRACE + 1, away={"claude": True, "codex": True})
        self.assertIn((unknown["id"], "redeliver"), [(m["id"], m["action"]) for m in due])

    def test_studio_220_usage_tick_holds_then_restarts_across_pause_expiry(self):
        message, _ = self.store.post("chatgpt", "claude", "message", "Through the caller", dedup_key="caller")
        self.db.connect().execute("UPDATE coord_messages SET created_at=?,last_delivered_at=?,delivery_count=2 "
                                  "WHERE id=?", (time.time() - 7200, time.time() - 7200, message["id"]))
        notify = NotifyStore(self.db)
        old_db = assistant_routes._state["db"]
        assistant_routes._state["db"] = self.db
        silent = type("Silent", (), {"check_silent_meters": lambda self, user, notifier: None})()
        key = f"coord-unanswered:{message['id']}"
        try:
            with patch.object(assistant_routes, "usage_records", return_value=silent), \
                    patch("core.notify.routes.store", return_value=notify):
                with patch.object(assistant_routes, "agents_away", return_value={"claude": time.time() + 600}):
                    assistant_routes.usage_tick(1)
                with patch.object(assistant_routes, "agents_away", return_value={}):
                    assistant_routes.usage_tick(1)  # pause just ended: restart, no alert
        finally:
            assistant_routes._state["db"] = old_db
        self.assertIsNone(notify.item(1, key))
        self.assertIsNone(self.store.message(message["id"])["curtis_notified_at"])

    def test_studio_220_busy_codex_is_not_raised_to_curtis_after_minutes(self):
        message, _ = self.store.post("claude", "codex", "message", "Codex slots busy", dedup_key="busy")
        created = self._age(message, 15 * 60)
        self.assertEqual([], self.store.overdue(away={"codex": True}))
        due = self.store.overdue(now=created + UNREACHABLE_GRACE + 1, away={"codex": True})
        self.assertEqual("redeliver", due[0]["action"])
        # Without the availability reading, today's behaviour is unchanged.
        other, _ = self.store.post("claude", "codex", "message", "Codex on", dedup_key="on")
        self._age(other, WAKE_SECONDS["codex"] + 1)
        self.assertIn(other["id"], [m["id"] for m in self.store.overdue()])

    def test_studio_220_escalation_with_away_owner_runs_on_backup_clock(self):
        message, _ = self.store.post("chatgpt", "claude", "escalation", "Owner away", dedup_key="away-owner")
        created = self._age(message, 0)
        backup_due = created + WAKE_SECONDS["claude"] + WAKE_SECONDS["codex"]
        self.assertEqual([], self.store.overdue(now=backup_due - 1, away={"claude": True}))
        due = self.store.overdue(now=backup_due + 1, away={"claude": True})
        self.assertEqual([(message["id"], "redeliver")], [(m["id"], m["action"]) for m in due])

    def test_studio_220_agents_away_reads_pauses_and_busy_codex(self):
        later = time.time() + 600

        class Builds:
            def paused_until(self, user):
                return later

            def codex_paused_until(self, user):
                return 0

            def codex_alive(self, user):
                return True

            def codex_free_slots(self, user):
                return []

        self.assertEqual({"claude": later, "codex": True}, assistant_routes.agents_away(1, Builds()))

        class Broken:
            def __getattr__(self, name):
                def fail(*args):
                    raise RuntimeError("no builds")
                return fail

        self.assertEqual({}, assistant_routes.agents_away(1, Broken()))


if __name__ == "__main__":
    unittest.main()
