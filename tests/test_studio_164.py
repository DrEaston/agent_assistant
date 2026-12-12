"""Agent coordination storage (Studio #164 step 2): policy versions, messages, routing, status rules, unread."""

import tempfile
import unittest
from pathlib import Path

from core.coordination.store import CoordinationStore, Invalid, Refused, curtis_only_changes
from database import Database, reset_current_user_id, set_current_user_id

POLICY = "ChatGPT audits every three hours.\nClaude verifies findings and promotes them into Studio.\n"


class Studio164CoordinationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "coord.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.answered = set()
        self.store = CoordinationStore(self.db, approval_check=lambda question_id: question_id in self.answered)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def finding(self, **extra):
        fields = dict(sender_role="chatgpt", recipient_role="claude", kind="finding", title="Lease taken back",
                      body="recover_duet requeues a live lease", severity="high",
                      evidence=["core/chat/builds.py:513"], dedup_key="audit-1641-lease")
        fields.update(extra)
        return self.store.post(**fields)

    def test_studio_164_policy_versions_are_kept_and_latest_wins(self):
        self.assertIsNone(self.store.policy("team"))
        first = self.store.set_policy("team", POLICY, "claude", "Copied from project #20")
        self.assertEqual(first["version"], 1)
        self.assertEqual(self.store.set_policy("team", POLICY, "claude", "retry")["id"], first["id"])
        second = self.store.set_policy("team", POLICY + "Codex builds on the laptop.\n", "claude", "Add Codex")
        self.assertEqual(second["version"], 2)
        self.assertEqual(self.store.policy("team")["version"], 2)
        self.assertEqual(self.store.policy("team", 1)["text"], POLICY.strip())
        self.assertEqual([row["version"] for row in self.store.policy_versions("team")], [1, 2])

    def test_studio_164_policy_change_touching_curtis_decisions_needs_his_answer(self):
        self.store.set_policy("team", POLICY, "claude", "Copied from project #20")
        risky = POLICY + "Agents may spend up to $20 without asking.\n"
        self.assertTrue(curtis_only_changes(POLICY, risky))
        with self.assertRaises(Refused):
            self.store.set_policy("team", risky, "chatgpt", "Speed things up")
        with self.assertRaises(Refused):
            self.store.set_policy("team", risky, "claude", "Speed things up", approval_question_id=7)
        self.answered.add(7)
        changed = self.store.set_policy("team", risky, "claude", "Curtis agreed", approval_question_id=7)
        self.assertEqual((changed["version"], changed["approval_question_id"]), (2, 7))
        with self.assertRaises(Refused):
            CoordinationStore(self.db).set_policy("team", POLICY, "claude", "Remove the spending line")

    def test_studio_164_durable_ids_and_retry_idempotence(self):
        message, created = self.finding()
        again, created_again = self.finding(body="different wording on retry")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(again["id"], message["id"])
        self.assertEqual(again["body"], "recover_duet requeues a live lease")
        auto, _ = self.store.post("codex", "claude", "message", "Build 412 done", body="tests pass")
        auto_again, created_auto = self.store.post("codex", "claude", "message", "Build 412 done", body="tests pass")
        self.assertEqual((auto_again["id"], created_auto), (auto["id"], False))
        same_key_other_sender, created_other = self.finding(sender_role="codex")
        self.assertTrue(created_other)
        self.assertNotEqual(same_key_other_sender["id"], message["id"])
        stored = self.store.message(message["id"])
        self.assertEqual((stored["status"], stored["evidence"], stored["severity"]),
                         ("open", ["core/chat/builds.py:513"], "high"))
        self.assertEqual([event["to_status"] for event in self.store.events(message["id"])], ["open"])

    def test_studio_164_recipient_routing_and_unread_per_worker(self):
        to_claude, _ = self.finding()
        to_all, _ = self.store.post("claude", "all", "message", "Policy v2 is out", dedup_key="policy-v2")
        to_duet, _ = self.store.post("claude", "duet", "message", "Take #172 next", dedup_key="duet-172")
        self.store.post("duet", "all", "message", "Lane check done", sender_id="claude-duet-task-1",
                        dedup_key="lane-0433")

        self.assertEqual(self.store.unread_count("codex", "laptop-1"), 2)  # policy + duet's note to all
        self.assertEqual(self.store.unread_count("duet", "claude-duet-task-1"), 2)  # not its own note
        self.assertEqual(self.store.unread_count("duet", "claude-duet-hourly-1"), 3)  # the other worker's note too
        self.assertEqual(self.store.unread_count("claude", ""), 2)  # the finding and Duet's note, not its own

        first = self.store.read_unread("duet", "claude-duet-task-1", limit=1)
        self.assertEqual([row["id"] for row in first], [to_all["id"]])
        self.assertEqual(self.store.unread_count("duet", "claude-duet-task-1"), 1)
        rest = self.store.read_unread("duet", "claude-duet-task-1")
        self.assertEqual([row["id"] for row in rest], [to_duet["id"]])
        self.assertEqual(self.store.read_unread("duet", "claude-duet-task-1"), [])
        self.assertEqual(self.store.unread_count("duet", "claude-duet-hourly-1"), 3)  # its own cursor
        self.assertEqual(self.store.mark_read("duet", "claude-duet-task-1", 1), to_duet["id"])  # never moves back
        self.assertNotIn(to_claude["id"], [row["id"] for row in self.store.read_unread("codex", "laptop-1")])

    def test_studio_164_status_rules_and_who_may_change_them(self):
        message, _ = self.finding()
        with self.assertRaises(Refused):
            self.store.set_status(message["id"], "acknowledged", "codex")
        acked = self.store.set_status(message["id"], "acknowledged", "claude", note="Looking")
        self.assertEqual(acked["status"], "acknowledged")
        with self.assertRaises(Refused):
            self.store.set_status(message["id"], "rejected", "chatgpt", note="never mind")
        with self.assertRaises(Invalid):
            self.store.set_status(message["id"], "rejected", "claude")
        with self.assertRaises(Invalid):
            self.store.set_status(message["id"], "promoted", "claude")
        rejected = self.store.set_status(message["id"], "rejected", "claude", note="Already fixed by #172")
        self.assertEqual(rejected["status"], "rejected")
        with self.assertRaises(Invalid):
            self.store.set_status(message["id"], "resolved", "claude")
        history = self.store.events(message["id"])
        self.assertEqual([(e["from_status"], e["to_status"], e["by_role"]) for e in history],
                         [("", "open", "chatgpt"), ("open", "acknowledged", "claude"),
                          ("acknowledged", "rejected", "claude")])
        other, _ = self.store.post("codex", "claude", "message", "Question about #164", dedup_key="q-164")
        with self.assertRaises(Refused):
            self.store.set_status(other["id"], "resolved", "chatgpt")
        self.assertEqual(self.store.set_status(other["id"], "resolved", "codex")["status"], "resolved")

    def test_studio_164_promotion_links_one_report_with_urgent_exception(self):
        message, _ = self.finding()
        with self.assertRaises(Refused):
            self.store.link_report(message["id"], 172, "chatgpt")
        promoted = self.store.link_report(message["id"], 172, "claude", note="Filed as #172")
        self.assertEqual((promoted["status"], promoted["linked_report_id"]), ("promoted", 172))
        self.assertEqual(self.store.link_report(message["id"], 172, "claude")["id"], message["id"])
        self.assertEqual(len(self.store.events(message["id"])), 2)  # the repeat link made no new event
        with self.assertRaises(Invalid):
            self.store.link_report(message["id"], 173, "claude")

        urgent, _ = self.finding(severity="urgent", dedup_key="pipeline-stalled", title="Pipeline stalled 2 hours")
        linked = self.store.link_report(urgent["id"], 180, "chatgpt", note="Filed directly: urgent")
        self.assertEqual((linked["status"], linked["linked_report_id"]), ("promoted", 180))
        added, _ = self.finding(dedup_key="extra-evidence")
        self.assertEqual(self.store.link_report(added["id"], 172, "claude", added_to=True)["status"], "added_to")
        codex_urgent, _ = self.finding(sender_role="codex", severity="urgent", dedup_key="codex-urgent")
        with self.assertRaises(Refused):
            self.store.link_report(codex_urgent["id"], 181, "codex")

    def test_studio_164_escalation_needs_owner_and_recovery_evidence(self):
        escalation, _ = self.store.post("chatgpt", "claude", "escalation", "No builds for 2 hours",
                                        severity="urgent", dedup_key="stall-1")
        self.assertEqual(escalation["status"], "detected")
        with self.assertRaises(Invalid):
            self.store.link_report(escalation["id"], 10, "claude")
        with self.assertRaises(Invalid):
            self.store.set_status(escalation["id"], "closed", "claude")  # filing alone isn't recovery
        with self.assertRaises(Refused):
            self.store.set_status(escalation["id"], "owner_named", "codex", owner_role="duet")
        named = self.store.set_status(escalation["id"], "owner_named", "claude", owner_role="duet")
        self.assertEqual(named["owner_role"], "duet")
        with self.assertRaises(Refused):
            self.store.set_status(escalation["id"], "acknowledged", "codex")
        self.store.set_status(escalation["id"], "acknowledged", "duet")
        with self.assertRaises(Invalid):
            self.store.set_status(escalation["id"], "recovering", "duet")
        self.store.set_status(escalation["id"], "recovering", "duet", evidence=["build 423 claimed"])
        self.store.set_status(escalation["id"], "verified", "duet", evidence=["PR #430 merged"])
        closed = self.store.set_status(escalation["id"], "closed", "claude", note="Work is moving")
        self.assertEqual(closed["status"], "closed")
        self.assertEqual([e["to_status"] for e in self.store.events(escalation["id"])],
                         ["detected", "owner_named", "acknowledged", "recovering", "verified", "closed"])

    def test_studio_164_everything_is_scoped_to_the_signed_in_user(self):
        message, _ = self.finding()
        self.store.set_policy("team", POLICY, "claude", "Copied from project #20")
        reset_current_user_id(self.token)
        self.token = set_current_user_id(2)
        self.assertIsNone(self.store.message(message["id"]))
        self.assertIsNone(self.store.policy("team"))
        self.assertEqual(self.store.unread_count("claude"), 0)
        reset_current_user_id(self.token)
        self.token = set_current_user_id(None)
        with self.assertRaises(Invalid):
            self.store.unread_count("claude")


if __name__ == "__main__":
    unittest.main()
