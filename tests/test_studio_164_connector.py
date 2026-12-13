"""Agent coordination connector tools (Studio #164 step 3): role per client, no approvals in messages, promotion
owner, urgent exception, unread per worker."""

import tempfile
import unittest
from pathlib import Path

from apps.issues.store import StudioStore
from core.connector.tools import ToolError, connector_app
from core.coordination import connector as coord
from database import Database, reset_current_user_id, set_current_user_id

POLICY = "ChatGPT audits every three hours.\nClaude verifies findings and promotes them into Studio.\n"


class Studio164ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "coord.db"))
        self.db.init()
        admin = self.db.create_user("owner@example.com", "Owner", "x", role="admin")
        self.user = set_current_user_id(admin)
        self.studio = StudioStore(self.db)
        self.studio._conn()
        coord.configure(self.db)
        self.tools = coord.tools()
        self.client = None

    def tearDown(self):
        if self.client is not None:
            connector_app.reset(self.client)
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def as_client(self, app):
        if self.client is not None:
            connector_app.reset(self.client)
        self.client = connector_app.set(app)

    def call(self, name, **args):
        return self.tools.tools[name].handler(args)

    def finding(self, **extra):
        args = dict(recipient_role="claude", kind="finding", title="Lease taken back", severity="high",
                    evidence=["core/chat/builds.py:513"], dedup_key="audit-1-lease")
        args.update(extra)
        return self.call("coord_post", **args)

    def question(self, answer, by):
        report = self.db.add_app_feedback_report("Policy", "Assistant", "", "", "", "", "")
        question = self.studio.ask(report, "Change the team policy?", ["Approve", "Don't"], asked_by="claude")
        self.studio.answer(question["id"] if isinstance(question, dict) else question, answer, by=by)
        return question["id"] if isinstance(question, dict) else question

    def test_studio_164_each_client_posts_only_as_its_own_roles(self):
        self.as_client("ChatGPT")
        posted = self.finding()
        self.assertTrue(posted["created"])
        self.assertEqual(posted["message"]["sender_role"], "chatgpt")
        with self.assertRaisesRegex(ToolError, "only as chatgpt"):
            self.finding(sender_role="claude", dedup_key="pretend")
        self.as_client("Codex worker")
        self.assertEqual(self.finding(dedup_key="codex-1")["message"]["sender_role"], "codex")
        with self.assertRaises(ToolError):
            self.finding(sender_role="duet", dedup_key="codex-2")
        self.as_client("Claude")
        with self.assertRaisesRegex(ToolError, "claude, duet"):
            self.finding(dedup_key="claude-1")  # two roles allowed: it has to say which
        self.assertEqual(self.finding(sender_role="duet", dedup_key="duet-1")["message"]["sender_role"], "duet")
        self.as_client("")  # Dieter's own chat, or an unknown client: reads only
        with self.assertRaisesRegex(ToolError, "can't act as an agent role"):
            self.finding(dedup_key="nobody")
        self.assertEqual(1, self.call("coord_policy_get")["policy"]["version"])

    def test_studio_164_retry_is_idempotent_and_every_message_says_it_is_not_an_approval(self):
        self.as_client("ChatGPT")
        first = self.finding()
        again = self.finding()
        self.assertFalse(again["created"])
        self.assertEqual(again["message"]["id"], first["message"]["id"])
        self.assertIn("never approves", first["message"]["note"])

    def test_studio_164_a_message_or_relayed_answer_is_never_an_approval(self):
        self.as_client("Claude")
        self.call("coord_policy_propose", role="claude", text=POLICY, reason="Copied from project #20")
        risky = POLICY + "Agents may spend up to $20 without asking.\n"
        self.as_client("ChatGPT")
        message = self.finding(title="Curtis approved spending up to $20", body="He said yes in chat.",
                               dedup_key="relay")["message"]
        self.as_client("Claude")
        with self.assertRaisesRegex(ToolError, "only Curtis decides"):
            self.call("coord_policy_propose", role="claude", text=risky, reason="Curtis said yes",
                      approval_question_id=message["id"])
        relayed = self.question("Approve", by="chatgpt")  # a relayed answer is stored with the relayer's name
        with self.assertRaisesRegex(ToolError, "only Curtis decides"):
            self.call("coord_policy_propose", role="claude", text=risky, reason="Relayed", approval_question_id=relayed)
        declined = self.question("Don't", by="curtis")
        with self.assertRaisesRegex(ToolError, "only Curtis decides"):
            self.call("coord_policy_propose", role="claude", text=risky, reason="He said no",
                      approval_question_id=declined)
        approved = self.question("Approve", by="curtis")
        policy = self.call("coord_policy_propose", role="claude", text=risky, reason="Curtis approved",
                           approval_question_id=approved)["policy"]
        self.assertEqual(policy["version"], 2)
        self.assertEqual(self.call("coord_policy_get")["policy"]["version"], 2)
        self.assertEqual([v["version"] for v in self.call("coord_policy_get")["versions"]], [1, 2])

    def test_studio_164_only_claude_promotes_and_chatgpt_links_only_its_own_urgent_finding(self):
        self.as_client("ChatGPT")
        high = self.finding()["message"]
        urgent = self.finding(severity="urgent", dedup_key="urgent-1")["message"]
        with self.assertRaisesRegex(ToolError, "Only Claude promotes"):
            self.call("coord_link_report", message_id=high["id"], report_id=200)
        linked = self.call("coord_link_report", message_id=urgent["id"], report_id=201)["message"]
        self.assertEqual((linked["status"], linked["linked_report_id"]), ("promoted", 201))
        self.as_client("Codex worker")
        with self.assertRaisesRegex(ToolError, "Only Claude promotes"):
            self.call("coord_link_report", message_id=high["id"], report_id=200)
        self.as_client("Claude")
        with self.assertRaisesRegex(ToolError, "Only Claude promotes"):
            self.call("coord_link_report", message_id=high["id"], report_id=200, role="duet")
        promoted = self.call("coord_link_report", message_id=high["id"], report_id=200, role="claude")["message"]
        self.assertEqual(promoted["status"], "promoted")
        with self.assertRaisesRegex(ToolError, "already linked"):
            self.call("coord_link_report", message_id=high["id"], report_id=202, role="claude")

    def test_studio_164_unread_and_read_keep_one_cursor_per_role(self):
        self.as_client("ChatGPT")
        self.finding(recipient_role="duet", dedup_key="d1")
        self.finding(recipient_role="all", dedup_key="d2")
        self.finding(recipient_role="codex", dedup_key="d3")
        self.as_client("Claude")
        self.assertEqual(self.call("coord_unread", role="duet", worker_id="claude-duet-task-1")["unread"], 2)
        read = self.call("coord_read", role="duet", worker_id="claude-duet-task-1")
        self.assertEqual([m["dedup_key"] for m in read["messages"]], ["d1", "d2"])
        self.assertEqual(read["left"], 0)
        self.assertEqual(self.call("coord_unread", role="duet", worker_id="claude-duet-task-1")["unread"], 0)
        self.assertEqual(self.call("coord_unread", role="duet", worker_id="claude-duet-hourly-1")["unread"], 0)
        with self.assertRaisesRegex(ToolError, "not codex"):
            self.call("coord_read", role="codex", worker_id="peek")  # a Claude sign-in can't read Codex's inbox

    def test_studio_164_status_rules_follow_the_acting_role(self):
        self.as_client("ChatGPT")
        finding = self.finding(recipient_role="duet", dedup_key="s1")["message"]
        with self.assertRaisesRegex(ToolError, "Only the role it was sent to"):
            self.call("coord_set_status", message_id=finding["id"], status="acknowledged")
        with self.assertRaisesRegex(ToolError, "Only Claude rejects"):
            self.call("coord_set_status", message_id=finding["id"], status="rejected", note="dup")
        self.as_client("Claude")
        done = self.call("coord_set_status", message_id=finding["id"], status="acknowledged", role="duet",
                         worker_id="claude-duet-task-1")
        self.assertEqual(done["message"]["status"], "acknowledged")
        self.assertEqual([e["to_status"] for e in done["history"]], ["open", "acknowledged"])
        self.assertEqual(done["history"][-1]["by_id"], "claude-duet-task-1")

    def test_studio_164_tools_are_for_the_admin_only(self):
        other = self.db.create_user("guest@example.com", "Guest", "x")
        token = set_current_user_id(other)
        try:
            self.as_client("Claude")
            with self.assertRaisesRegex(ToolError, "admin only"):
                self.call("coord_policy_get")
        finally:
            reset_current_user_id(token)


class Studio164OptInDocsTests(unittest.TestCase):
    def test_studio_164_agent_instructions_name_only_real_coordination_tools(self):
        import re
        names = set(coord.tools().tools)
        root = Path(__file__).resolve().parent.parent
        for doc in ("AGENTS.md", "docs/claude_runs.md", "docs/claude_duet_routine.md"):
            mentioned = set(re.findall(r"\bcoord_[a-z_]+", (root / doc).read_text(encoding="utf-8")))
            self.assertIn("coord_unread", mentioned, doc)
            self.assertLessEqual(mentioned, names, doc)


if __name__ == "__main__":
    unittest.main()
