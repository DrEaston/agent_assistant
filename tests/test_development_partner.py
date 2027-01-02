"""Studio #496. Synthetic identities, local sessions and an in-memory database only."""

import re
import secrets
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.assistant.repos import Repos
from apps.issues import connector, routes
from apps.issues.store import StudioStore
from core.connector.oauth import OAuth
from core.connector.tools import ToolError
from core.invitations import Invitations, InvalidInvite, PARTNER, PARTNER_HOME as HOME
from database import Database, reset_current_user_id, set_current_user_id


class PartnerTests(unittest.TestCase):
    def setUp(self):
        import api
        self.api = api
        self.db = Database(":memory:")
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.enterContext(patch.object(api, "db", self.db))
        self.enterContext(patch.dict(routes._state, db=self.db, store=StudioStore(self.db)))
        self.owner = self.db.create_user("owner@example.org", "Owner", "x", "admin")
        self.outsider = self.db.create_user("visitor@example.org", "Visitor", "x")
        self.admin = self.client(self.owner)
        self.visitor = self.client(self.outsider)
        self.invites = Invitations(self.db)
        self.addCleanup(reset_current_user_id, set_current_user_id(self.owner))
        self.project = self.db.add_project("Test project", "Hidden briefing")
        self.private = self.db.add_project("Hidden project")
        self.base = f"{HOME}/{self.project}"
        self.db.add_note(self.project, "Manual note")
        self.db.add_note(self.project, "Hidden build", source_build_id=17)
        self.db.add_note(self.project, "Hidden result (Lab run 12)")
        self.db.add_note(self.project, "Research review answers from Hidden result:")
        self.db.add_note(self.project, "From a Claude chat, Jan 1: Done: Hidden session")
        Repos(self.db).set_lives_in(self.project, "github:synthetic/project")
        Repos(self.db).record({"repo": "project", "subject": "Hidden activity", "kind": "commit"})
        self.db.add_recommended_action(self.project, "First task")
        self.db.upsert_project_artifact(self.project, "Plan", "plan", "Reviewed text")
        self.db.upsert_project_artifact(self.project, "Hidden research", "study", artifact_type="research_review")
        for pid, uid, title in ((self.project, self.owner, "Eligible draft"),
                                (self.private, self.owner, "Hidden report"),
                                (self.project, self.outsider, "Hidden submission")):
            self.conn.execute("""INSERT INTO app_feedback_reports
                (title,raw_feedback,user_id,destination_project_id,reporter_email) VALUES (?,?,?,?,?)""",
                              (title, "Report body", uid, pid, "hidden@example.org"))
        self.db._commit()

    def client(self, uid=None):
        client = TestClient(self.api.app, base_url="https://testserver", follow_redirects=False)
        self.addCleanup(client.close)
        if uid:
            token = secrets.token_urlsafe(24)
            self.db.create_session(uid, self.api.hash_session_token(token), "2099-01-01")
            client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def enroll(self, name="editor"):
        email = name + "@example.org"
        uid = self.db.create_user(email, name, "x", PARTNER)
        invite = self.invites.create(PARTNER, email, name, self.owner)
        self.invites.accept(invite["token"], email, uid)
        return uid, self.client(uid)

    def preview(self, uid):
        page = self.admin.post(self.base + "/preview", data={"recipient": uid})
        self.assertEqual(200, page.status_code, page.text[:300])
        for item in ("Test project", "Manual note", "First task", "Reviewed text", "Eligible draft", "Report body"):
            self.assertIn(item, page.text)
        self.assertNotIn("Hidden ", page.text)
        self.assertNotIn("hidden@example.org", page.text)
        return {"recipient": uid, "token": re.search(r'name="token" value="([^"]+)"', page.text)[1]}

    def share(self, uid):
        result = self.admin.post(self.base + "/confirm", data=self.preview(uid))
        self.assertEqual(303, result.status_code, result.text)
        return result.headers["location"]

    def test_named_join_owner_gates_expiration_and_private_account(self):
        email = "test@example.org"
        with self.assertRaises(InvalidInvite):
            self.invites.create(PARTNER, email, "Editor", self.outsider)
        with self.assertRaises(InvalidInvite):
            self.invites.create(PARTNER, "visitor@example.org", "Editor", self.owner)
        expired = self.invites.create(PARTNER, email, "Editor", self.owner, now=datetime.utcnow()-timedelta(days=8))
        self.assertIsNone(self.invites.inspect(expired["token"]))
        data = {"name": "Editor", "email": email, "app_name": PARTNER}
        self.assertEqual(403, self.visitor.post("/admin/invitations", data=data).status_code)
        page = self.admin.post("/admin/invitations", data=data)
        self.assertEqual(200, page.status_code)
        path = re.search(r'/join/[A-Za-z0-9_-]+', page.text)[0]
        client = self.client()
        wrong = client.post(path, data=dict(data, email="wrong@example.org", password="test-only"))
        self.assertIn("named on this invitation", wrong.text)
        self.assertIsNone(self.db.get_user_by_email("wrong@example.org"))
        joined = client.post(path, data=dict(data, password="test-only"))
        self.assertEqual(HOME, joined.headers.get("location"))
        self.assertEqual(PARTNER, self.db.get_user_by_email(email)["role"])
        self.assertIsNone(self.invites.inspect(path.split("/")[-1]))
        self.assertIn("No shared projects", client.get(HOME).text)

    def test_preview_rechecks_contents_recipient_owner_and_location(self):
        uid, editor = self.enroll()
        other, _ = self.enroll("second")
        data = self.preview(uid)
        self.assertEqual(404, editor.post(self.base + "/preview", data=data).status_code)
        self.assertEqual(404, self.visitor.post(self.base + "/confirm", data=data).status_code)
        self.assertEqual(409, self.admin.post(self.base + "/confirm", data=dict(data, recipient=other)).status_code)
        self.db.add_note(self.project, "New private change")
        self.assertEqual(409, self.admin.post(self.base + "/confirm", data=data).status_code)
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM project_shares").fetchone()[0])
        Repos(self.db).set_lives_in(self.project, "local:synthetic")
        self.assertEqual(404, self.admin.post(self.base + "/preview", data=data).status_code)
        study = self.db.add_project("Private study", project_type="research")
        self.assertEqual(404, self.admin.get(f"{HOME}?project={study}").status_code)

    def test_legacy_sharing_and_household_sync_never_grant_personal_access(self):
        uid, editor = self.enroll()
        data = {"permission": "edit", "email": "editor@example.org"}
        path = f"/projects/{self.project}/share"
        self.assertEqual(400, self.admin.post("/api" + path, json=data).status_code)
        self.assertEqual(400, self.admin.post(path, data=data).status_code)
        self.assertFalse(self.db.share_project(self.project, uid, "edit"))
        self.assertFalse(self.db.share_project(self.project, uid, PARTNER))
        meal = self.conn.execute("INSERT INTO recipe_complete_meals(source_group_id,user_id) VALUES (1,?)",
                                 (self.owner,)).lastrowid
        self.db.share_recipe_library_with_all_users()
        self.assertFalse(self.db.share_recipe("meal", meal, uid))
        self.assertIsNone(self.conn.execute("SELECT 1 FROM recipe_shares WHERE shared_with_user_id=?", (uid,)).fetchone())
        self.assertIn("No shared projects", editor.get(HOME).text)

    def test_second_admin_cannot_issue_or_revoke_owner_invites_or_open_project(self):
        admin = self.db.create_user("admin@example.org", "Other admin", "x", "admin")
        client = self.client(admin)
        uid, _ = self.enroll()
        invite = self.invites.create(PARTNER, "third@example.org", "Third", self.owner)
        data = {"name": "Other", "app_name": PARTNER, "email": "different@example.org"}
        self.assertEqual(400, client.post("/admin/invitations", data=data).status_code)
        self.assertEqual(403, client.post(f"/admin/invitations/{invite['id']}/revoke").status_code)
        self.assertIsNotNone(self.invites.inspect(invite["token"]))
        self.assertEqual(303, self.admin.post(f"/admin/invitations/{invite['id']}/revoke").status_code)
        self.assertIsNone(self.invites.inspect(invite["token"]))
        self.assertEqual(404, client.get(self.share(uid)).status_code)
        mid = self.invites.list()["memberships"][0]["id"]
        self.assertEqual(403, client.post(f"/admin/memberships/{mid}/deactivate").status_code)

    def test_editor_is_scoped_to_reviewed_copy_and_cannot_release(self):
        uid, editor = self.enroll()
        other, stranger = self.enroll("second")
        url = self.share(uid)
        self.db.add_note(self.project, "Hidden later")
        self.assertIn("Test project", editor.get(HOME).text)
        self.assertNotIn("Test project", stranger.get(HOME).text)
        page = editor.get(url)
        self.assertEqual(200, page.status_code)
        self.assertNotIn("Hidden", page.text)
        self.assertNotIn("Set priority", page.text)
        self.assertIn("Set priority", self.admin.get(url).text)
        self.assertIn("no-store", page.headers["cache-control"])
        for client in (self.visitor, stranger):
            self.assertEqual(404, client.get(url).status_code)
            self.assertEqual(404, client.post(url + "/items", data={"kind": "review", "body": "x"}).status_code)
        self.assertEqual(404, editor.get(url.replace(self.base, f"{HOME}/{self.private}")).status_code)
        def item(kind):
            return self.conn.execute("SELECT id FROM studio_shared_items WHERE kind=?", (kind,)).fetchone()[0]
        for kind in ("task", "draft", "artifact"):
            edit = {"body": "Revised", "item": item(kind), "revision": 1}
            self.assertEqual(303, editor.post(url + "/items", data=edit).status_code)
            self.assertEqual(404, editor.post(url + "/items", data=edit).status_code)
        for kind in ("review", "comment", "draft", "task", "artifact"):
            data = {"kind": kind, "body": "<script>test</script>"}
            if kind == "comment":
                data["report"] = item("draft")
            self.assertEqual(303, editor.post(url + "/items", data=data).status_code)
        self.assertIn("On draft #", self.admin.get(url).text)
        self.assertNotIn("<script>test</script>", self.admin.get(url).text)
        self.assertEqual(400, editor.post(url + "/items", data={"kind": "build", "body": "x"}).status_code)
        self.assertEqual(404, editor.post(url + "/priority", data={"score": 5}).status_code)
        self.assertEqual(303, self.admin.post(url + "/priority", data={"score": 5}).status_code)
        self.assertEqual(5, self.db.get_project_by_id(self.project)["priority_score"])
        self.assertEqual("First task", self.db.get_recommended_actions(self.project)[0]["action"])
        self.assertEqual(3, self.conn.execute("SELECT count(*) FROM app_feedback_reports").fetchone()[0])
        self.assertEqual(404, editor.post(url + "/revoke").status_code)
        self.assertEqual(303, self.admin.post(url + "/revoke").status_code)
        self.assertEqual(404, editor.get(url).status_code)
        self.assertEqual(404, editor.post(url + "/items", data=data).status_code)

    def test_expired_and_replayed_preview_cannot_reopen_an_old_copy(self):
        uid, editor = self.enroll()
        data = self.preview(uid)
        self.conn.execute("UPDATE studio_share_previews SET created_at=datetime('now','-1 hour')")
        self.db._commit()
        self.assertEqual(409, self.admin.post(self.base + "/confirm", data=data).status_code)
        data = self.preview(uid)
        url = self.admin.post(self.base + "/confirm", data=data).headers["location"]
        self.assertEqual(303, self.admin.post(url + "/revoke").status_code)
        self.assertEqual(409, self.admin.post(self.base + "/confirm", data=data).status_code)
        self.assertNotEqual(url, self.share(uid))
        self.assertEqual(404, editor.get(url).status_code)

    def test_no_personal_web_admin_worker_or_connector_access_and_session_revocation(self):
        uid, editor = self.enroll()
        url = self.share(uid)
        for path in ("/apps/recipes", "/apps/trainer", "/memory", "/chat", "/admin/members",
                     "/apps/issues", "/apps/issues/1", "/apps/assistant/repos", "/oauth/authorize",
                     f"/projects/{self.project}", f"/projects/{self.private}", "/mcp"):
            self.assertEqual(403, editor.get(path).status_code, path)
        for path in ("/admin/invitations", "/admin/invitations/1/revoke", "/admin/memberships/1/deactivate",
                     "/admin/members/1/role", "/admin/members/1/ai-grant", "/apps/issues/merges/1",
                     "/chat/api/builds/1/finish", "/api/projects/activity", f"/projects/{self.project}/update",
                     f"/projects/{self.project}/start-now", f"/projects/{self.project}/lives-in"):
            self.assertEqual(403, editor.post(path).status_code, path)
        self.assertEqual(404, self.visitor.get(f"/projects/{self.project}").status_code)
        self.assertEqual(403, self.visitor.get("/apps/issues/1").status_code)
        self.assertNotEqual(200, self.client().get(url).status_code)
        oauth = OAuth(self.db, self.db.get_user_by_id)
        access = oauth.issue("synthetic", uid, "dieter")["access_token"]
        self.assertIsNone(oauth.user_for_token(access))
        for actor in (uid, self.outsider):
            token = set_current_user_id(actor)
            try:
                self.assertIsNone(self.db.get_project_by_id(self.project))
                self.assertEqual([], self.db.get_all_projects())
                self.assertEqual([], self.db.get_visible_projects())
                with self.assertRaises(ToolError):
                    connector.list_reports({})
                if actor == uid:
                    repos = Repos(self.db)
                    device = repos.create_token()
                    self.assertIsNone(repos.connector_user(device))
                    self.assertIsNone(repos.user_for_token(device))
                    self.assertEqual((None, "unauthorized"), repos.authorize_request(device, "activity"))
            finally:
                reset_current_user_id(token)
        mid = self.invites.list()["memberships"][0]["id"]
        self.assertEqual(303, self.admin.post(f"/admin/memberships/{mid}/deactivate").status_code)
        self.assertEqual(303, editor.get(url).status_code)
        self.assertEqual(404, self.client(uid).get(url).status_code)
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM project_shares").fetchone()[0])
