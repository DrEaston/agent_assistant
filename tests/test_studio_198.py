"""Members invites from a chat (Studio #198). Made-up people and addresses only."""

import secrets
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from core import invitations_connector as members
from core.connector.tools import ToolError
from core.launch_checklist import LaunchChecklist
from database import Database, reset_current_user_id, set_current_user_id


class Studio198MemberInviteTests(unittest.TestCase):
    def setUp(self):
        import api

        self.api = api
        self.old_db = api.db
        self.old_state = dict(members._state)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio198.db"))
        self.db.init()
        api.db = self.db
        members.configure(self.db)
        self.admin = self.db.create_user("synthetic-owner@example.com", "Synthetic Owner", "x", "admin")
        self.member = self.db.create_user("synthetic-member@example.com", "Synthetic Member", "x")
        self.as_user(self.admin)

    def tearDown(self):
        reset_current_user_id(self.token)
        members._state.update(self.old_state)
        self.api.db = self.old_db
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def as_user(self, user_id):
        if getattr(self, "token", None) is not None:
            reset_current_user_id(self.token)
        self.token = set_current_user_id(user_id)

    def tools(self):
        return members.tools()

    def call(self, tool, **args):
        return self.tools().call(tool, args)

    def test_studio_198_a_kitchen_invite_shows_on_the_members_page_like_one_made_there(self):
        made = self.call("members_invite", app="kitchen", email="Cook@Example.com", name="Sample Cook")
        self.assertTrue(made["invited"])
        self.assertEqual(made["email"], "cook@example.com")
        self.assertIn("/join/", made["link"])
        row = self.db.connect().execute("SELECT * FROM named_invitations").fetchone()
        self.assertEqual((row["app"], row["normalized_email"], row["display_name"], row["inviter_user_id"]),
                         ("kitchen", "cook@example.com", "Sample Cook", self.admin))
        self.assertNotIn(made["link"].rsplit("/", 1)[-1], row["token_hash"])  # the store keeps only a hash
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.admin, self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        page = client.get("/admin/members")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Sample Cook", page.text)
        self.assertIn("cook@example.com", page.text)
        # The link it handed back is the one the join page accepts.
        join = client.get("/join/" + made["link"].rsplit("/", 1)[-1])
        self.assertEqual(join.status_code, 200)

    def test_studio_198_name_is_optional_and_reinviting_cancels_the_old_link(self):
        first = self.call("members_invite", app="kitchen", email="cook@example.com")
        self.assertEqual(first["name"], "cook")
        second = self.call("members_invite", app="kitchen", email="cook@example.com", name="Sample Cook")
        self.assertTrue(any("earlier pending invite" in note for note in second["notes"]))
        listed = self.call("members_list_invites", app="kitchen")["invites"]
        self.assertEqual({i["id"]: i["status"] for i in listed},
                         {first["id"]: "revoked", second["id"]: "pending"})

    def test_studio_198_lists_pending_and_accepted_and_cancels_one(self):
        from core.invitations import Invitations

        pending = self.call("members_invite", app="kitchen", email="cook@example.com", name="Sample Cook")
        accepted = self.call("members_invite", app="kitchen", email="synthetic-member@example.com", name="Member")
        Invitations(self.db).accept(accepted["link"].rsplit("/", 1)[-1], "synthetic-member@example.com", self.member)
        result = self.call("members_list_invites")
        self.assertEqual(result["counts"]["pending"], 1)
        self.assertEqual(result["counts"]["accepted"], 1)
        self.assertNotIn("token", str(result))
        only_pending = self.call("members_list_invites", status="pending")["invites"]
        self.assertEqual([i["id"] for i in only_pending], [pending["id"]])
        cancelled = self.call("members_cancel_invite", email="cook@example.com")
        self.assertEqual(cancelled["invite"]["status"], "revoked")
        self.assertIsNone(Invitations(self.db).inspect(pending["link"].rsplit("/", 1)[-1]))
        with self.assertRaisesRegex(ToolError, "accepted"):
            self.call("members_cancel_invite", id=accepted["id"])
        with self.assertRaisesRegex(ToolError, "already has Kitchen access"):
            self.call("members_invite", app="kitchen", email="synthetic-member@example.com")

    def test_studio_198_trainer_invites_say_when_strava_cannot_take_another_athlete(self):
        made = self.call("members_invite", app="trainer", email="runner@example.com", name="Sample Runner")
        self.assertFalse(made["strava_ready"])
        self.assertTrue(any("can't connect Strava yet" in note for note in made["notes"]))
        checklist = LaunchChecklist(self.db)
        for item in checklist.list():
            checklist.set(item["key"], True)
        ready = self.call("members_invite", app="trainer", email="runner2@example.com", name="Second Runner")
        self.assertTrue(ready["strava_ready"])
        self.assertEqual(ready["notes"], [])
        kitchen = self.call("members_invite", app="kitchen", email="cook@example.com")
        self.assertIsNone(kitchen["strava_ready"])

    def test_studio_198_only_the_admin_can_invite_and_bad_input_is_refused(self):
        self.as_user(self.member)
        for tool, args in (("members_invite", {"app": "kitchen", "email": "cook@example.com"}),
                           ("members_list_invites", {}), ("members_cancel_invite", {"id": 1})):
            with self.assertRaisesRegex(ToolError, "admin only"):
                self.call(tool, **args)
        self.as_user(self.admin)
        with self.assertRaisesRegex(ToolError, "kitchen or trainer"):
            self.call("members_invite", app="music", email="cook@example.com")
        with self.assertRaisesRegex(ToolError, "email"):
            self.call("members_invite", app="kitchen", email="not-an-email")
        self.assertEqual(self.call("members_list_invites")["invites"], [])

    def test_studio_198_the_tools_are_on_the_connector(self):
        names = {tool.name for toolset in self.api.CONNECTOR_TOOLSETS for tool in toolset.tools.values()}
        self.assertTrue({"members_invite", "members_list_invites", "members_cancel_invite"} <= names)


if __name__ == "__main__":
    unittest.main()
