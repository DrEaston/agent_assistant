"""Shared information requests (Studio #206): protocol, claims, provenance, dispatch and fallback."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.coordination import info_connector
from core.coordination.info_requests import DELIVERY_SECONDS, LEASE_SECONDS, InfoRequests
from core.coordination.store import Invalid, Refused
from core.connector.tools import ToolError, connector_app
from database import Database, reset_current_user_id, set_current_user_id

STATEMENTS = [{"text": "The seller wanted a deposit.", "label": "user_statement"},
              {"text": "The price looks high.", "label": "agent_inference"}]


class Studio206InfoRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "info.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.now = [1000.0]
        self.sent = []
        self.store = InfoRequests(self.db, clock=lambda: self.now[0])
        conn = self.db.connect()
        conn.execute("INSERT INTO projects (name) VALUES ('Synthetic project')")
        conn.commit()
        self.pid = conn.execute("SELECT id FROM projects WHERE name='Synthetic project'").fetchone()["id"]

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def ask(self, **extra):
        fields = dict(sender_role="chatgpt", project_id=self.pid, question="What did the seller say?",
                      target_role="claude", dedup_key="k1")
        fields.update(extra)
        return self.store.create(**fields)

    def lane(self, role, accept=True):
        self.store.dispatchers[role] = lambda request: (self.sent.append((role, request["id"])) or accept)

    def test_studio_206_inbox_lane_delivers_to_agent_inbox_and_ack_confirms(self):
        from core.coordination.store import CoordinationStore
        coord = CoordinationStore(self.db)
        self.store.dispatchers.update(info_connector.inbox_dispatchers(coord))
        request, _ = self.ask(target_role="any", dedup_key="lane1")
        self.assertEqual(request["status"], "delivering")
        inbox = coord.read_unread("claude")
        self.assertEqual(len(inbox), 1)
        self.assertIn(f"#{request['id']}", inbox[0]["title"])
        acked = self.store.acknowledge(request["id"], "claude")
        self.assertEqual(acked["status"], "available")
        # an agent is never asked about its own request
        own, _ = self.ask(sender_role="claude", target_role="claude", dedup_key="lane2")
        self.assertEqual(own["status"], "available")

    def test_studio_206_create_is_idempotent_and_needs_a_real_project(self):
        first, created = self.ask()
        again, created_again = self.ask()
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(first["status"], "available")  # no lane installed: discoverable
        with self.assertRaises(Invalid):
            self.ask(project_id=9999, dedup_key="k2")
        with self.assertRaises(Invalid):
            self.ask(question=" ", dedup_key="k3")

    def test_studio_206_only_the_target_role_sees_and_claims_it(self):
        request, _ = self.ask()
        self.assertEqual([r["id"] for r in self.store.list("claude")], [request["id"]])
        self.assertEqual(self.store.list("codex"), [])
        with self.assertRaises(Refused):
            self.store.read(request["id"], "codex")
        with self.assertRaises(Refused):
            self.store.claim(request["id"], "codex")

    def test_studio_206_claim_is_exclusive_and_the_lease_expires(self):
        request, _ = self.ask(target_role="any")
        _, claimed = self.store.claim(request["id"], "claude", "w1")
        self.assertTrue(claimed)
        held, other = self.store.claim(request["id"], "codex", "w2")
        self.assertFalse(other)
        self.assertEqual(held["claimant_role"], "claude")
        with self.assertRaises(Refused):
            self.store.respond(request["id"], "codex", "answer", "x", "w2", sources=["a"], statements=STATEMENTS)
        self.now[0] += LEASE_SECONDS + 1
        self.assertEqual(self.store.get(request["id"])["status"], "available")
        _, claimed = self.store.claim(request["id"], "codex", "w2")
        self.assertTrue(claimed)
        events = [e["event"] for e in self.store.read(request["id"], "codex")["events"]]
        self.assertIn("lease_expired", events)

    def test_studio_206_answer_needs_sources_labels_and_saves_a_project_note(self):
        request, _ = self.ask()
        for bad in (dict(answer=""), dict(answer="ok", sources=["note:1"]),
                    dict(answer="ok", statements=[{"text": "x", "label": "guess"}], sources=["n"]),
                    dict(answer="ok", statements=[{"text": "t", "label": "agent_inference"}])):
            with self.assertRaises(Invalid):
                self.store.respond(request["id"], "claude", "answer", **bad)
        out = self.store.respond(request["id"], "claude", "answer", "Deposit asked.", sources=["project note 3"],
                                 statements=STATEMENTS)
        self.assertEqual(out["request"]["status"], "answered")
        notes = self.db.get_notes(self.pid)
        self.assertTrue(any("Information request #" in n["content"] and "[user_statement]" in n["content"]
                            for n in notes))

    def test_studio_206_a_failed_project_note_refuses_the_answer(self):
        request, _ = self.ask()
        def broken(project_id, text):
            raise RuntimeError("disk")
        with self.assertRaises(Invalid):
            self.store.respond(request["id"], "claude", "answer", "A", sources=["s"], statements=STATEMENTS,
                               note_writer=broken)
        self.assertEqual(self.store.read(request["id"], "claude")["responses"], [])
        self.assertEqual(self.store.get(request["id"])["status"], "available")

    def test_studio_206_missing_and_inaccessible_are_explicit_never_invented(self):
        request, _ = self.ask()
        with self.assertRaises(Invalid):
            self.store.respond(request["id"], "claude", "inaccessible", "Can't read it")
        out = self.store.respond(request["id"], "claude", "inaccessible", "I can't read the seller thread.",
                                 sources=["chat: seller thread"], limitations="private chat of another AI")
        self.assertEqual(out["responses"][0]["kind"], "inaccessible")

    def test_studio_206_correction_adds_a_response_and_keeps_the_old_one(self):
        request, _ = self.ask()
        first = self.store.respond(request["id"], "claude", "answer", "A", sources=["s"], statements=STATEMENTS)
        old = first["responses"][0]["id"]
        second = self.store.respond(request["id"], "claude", "answer", "B", sources=["s"], statements=STATEMENTS,
                                    supersedes=old)
        self.assertEqual(len(second["responses"]), 2)
        self.assertEqual(second["responses"][1]["supersedes"], old)

    def test_studio_206_only_the_requester_closes_and_claimant_can_release(self):
        request, _ = self.ask()
        with self.assertRaises(Refused):
            self.store.close(request["id"], "claude", "done")
        self.store.claim(request["id"], "claude", "w1")
        released = self.store.close(request["id"], "claude", "can't", "w1", release=True)
        self.assertEqual(released["status"], "available")
        self.assertEqual(self.store.close(request["id"], "chatgpt", "thanks")["status"], "closed")

    def test_studio_206_dispatch_acknowledgment_then_late_ack_cannot_steal(self):
        self.lane("claude")
        request, _ = self.ask()
        self.assertEqual(request["status"], "delivering")
        self.assertEqual(self.sent, [("claude", request["id"])])
        self.assertEqual(self.store.acknowledge(request["id"], "claude")["status"], "available")
        self.store.claim(request["id"], "claude", "w1")
        self.assertEqual(self.store.acknowledge(request["id"], "claude")["status"], "claimed")

    def test_studio_206_unacknowledged_delivery_tries_the_fallback_once_then_waits(self):
        self.lane("claude")
        self.lane("codex")
        request, _ = self.ask(fallback_role="codex")
        self.now[0] += DELIVERY_SECONDS + 1
        swept = self.store.get(request["id"])
        self.assertEqual(swept["status"], "delivering")
        self.assertEqual(self.sent, [("claude", request["id"]), ("codex", request["id"])])
        self.now[0] += DELIVERY_SECONDS + 1
        final = self.store.get(request["id"])
        self.assertEqual(final["status"], "available")  # no third try
        self.assertEqual(len(self.sent), 2)

    def test_studio_206_refused_delivery_with_no_fallback_stays_discoverable(self):
        self.lane("claude", accept=False)
        request, _ = self.ask()
        self.assertEqual(request["status"], "available")
        events = [e["event"] for e in self.store.read(request["id"], "chatgpt")["events"]]
        self.assertIn("delivery_refused", events)
        self.assertIn("no_fallback", events)

    def test_studio_206_any_target_skips_the_sender_and_response_time_is_bounded(self):
        self.lane("chatgpt")
        self.lane("codex")
        request, _ = self.ask(target_role="any")
        self.assertEqual(self.sent, [("codex", request["id"])])
        far, _ = self.ask(dedup_key="far", response_seconds=10 ** 9)
        self.assertLessEqual(far["response_deadline"] - far["created_at"], 7 * 24 * 3600)
        self.now[0] += 8 * 24 * 3600
        self.assertEqual(self.store.get(far["id"])["status"], "timed_out")

    def test_studio_206_requests_stay_with_their_user(self):
        request, _ = self.ask()
        other = set_current_user_id(2)
        try:
            self.assertEqual(self.store.list("claude"), [])
            with self.assertRaises(Invalid):
                self.store.read(request["id"], "claude")
        finally:
            reset_current_user_id(other)

    def test_studio_206_no_build_queue_or_external_contact_path(self):
        source = Path(info_connector.__file__).read_text() + Path(InfoRequests.__module__.replace(".", "/") + ".py").read_text()
        for word in ("studio_request_change", "app_feedback_reports", "requests.post", "urllib", "smtplib", "overage"):
            self.assertNotIn(word, source)


class Studio206ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "info.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        info_connector.coord.configure(self.db)
        info_connector.configure(self.db)
        conn = self.db.connect()
        conn.execute("INSERT INTO projects (name) VALUES ('P')")
        conn.commit()
        self.app = connector_app.set("ChatGPT")

    def tearDown(self):
        connector_app.reset(self.app)
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_206_tools_exist_and_need_an_agent_sign_in(self):
        names = set(info_connector.tools().tools)
        self.assertEqual(names, {"info_request_create", "info_request_list", "info_request_get",
                                 "info_request_claim", "info_request_ack", "info_request_respond",
                                 "info_request_close"})
        connector_app.set("")
        with mock.patch("core.coordination.connector._admin"):
            with self.assertRaises(ToolError):
                info_connector.list_requests({})

    def test_studio_206_create_then_another_agent_lists_it(self):
        with mock.patch("core.coordination.connector._admin"):
            made = info_connector.create({"project_id": 1, "question": "Q?", "target_role": "claude",
                                          "dedup_key": "z"})
            self.assertTrue(made["created"])
            self.assertIn("Standing policy", made["policy"])
            connector_app.set("Claude")
            listed = info_connector.list_requests({"role": "claude", "project_id": 1})
            self.assertEqual([r["id"] for r in listed["requests"]], [made["request"]["id"]])

    def test_studio_220_request_ack_also_acknowledges_its_inbox_message(self):
        with mock.patch("core.coordination.connector._admin"):
            made = info_connector.create({"project_id": 1, "question": "Q?", "target_role": "claude",
                                          "dedup_key": "ack-pointer"})
            request_id = made["request"]["id"]
            connector_app.set("Claude")
            info_connector.acknowledge({"role": "claude", "request_id": request_id, "worker_id": "routine"})
            pointer = info_connector.coord._store().read_unread("claude")[0]
            self.assertEqual("acknowledged", pointer["status"])


if __name__ == "__main__":
    unittest.main()
