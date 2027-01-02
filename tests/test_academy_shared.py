"""Shared Academy classes with synthetic members and no external calls."""
import secrets
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.academy import routes
from apps.academy.store import AcademyStore
from core.invitations import Invitations, PARTNER
from database import Database

HOME = "/academy/shared"


class SharedTests(unittest.TestCase):
    def setUp(self):
        import api
        self.api = api
        self.db = Database(":memory:")
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.enterContext(patch.object(api, "db", self.db))
        self.enterContext(patch.object(routes, "store", AcademyStore(self.db)))
        self.members = Invitations(self.db)
        self.members._conn()
        self.owner = self.account("creator", "admin")
        self.editor = self.account("editor")
        self.reader = self.account("reader")
        self.reviewer = self.account("reviewer")
        self.outside = self.account("outside")
        self.url = self.create(self.owner, "Synthetic class")

    def account(self, name, role=PARTNER):
        email = name + "@example.org"
        uid = self.db.create_user(email, name, "x", role)
        if role == PARTNER:
            self.conn.execute("""INSERT INTO app_memberships(app,normalized_email,user_id,created_at,activated_at)
                VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""", (PARTNER, email, uid))
            self.db._commit()
        client = TestClient(self.api.app, base_url="https://testserver", follow_redirects=False)
        self.addCleanup(client.close)
        token = secrets.token_urlsafe(24)
        self.db.create_session(uid, self.api.hash_session_token(token), "2099-01-01")
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        client.uid, client.email = uid, email
        return client

    def create(self, client, title):
        response = client.post(HOME, data=dict(title=title, creator=self.outside.uid))
        self.assertEqual(303, response.status_code, response.text)
        return response.headers["location"]

    def grant(self, client, *rights, url=None, creator=None, previous=0):
        response = (creator or self.owner).post((url or self.url) + "/grant", data=dict(
            email=client.email, rights=list(rights), previous=previous))
        self.assertEqual(303, response.status_code, response.text)

    def test_membership_is_not_a_grant_and_only_creator_can_share(self):
        second = self.create(self.editor, "<script>private</script>")
        self.assertNotIn("<script>private", self.editor.get(second).text)
        self.assertNotIn("Synthetic class", self.editor.get(HOME).text)
        self.assertEqual(404, self.owner.get(second).status_code)
        self.assertEqual(403, self.editor.get("/academy").status_code)
        self.assertEqual(403, self.editor.get(HOME + "/1/other").status_code)
        self.assertEqual(404, self.account("visitor", "user").get(HOME).status_code)
        self.grant(self.editor, "edit")
        page = self.editor.get(self.url)
        self.assertIn("no-store", page.headers["cache-control"])
        self.assertNotIn("Collaborators", page.text)
        data = dict(email=self.outside.email, rights="learn")
        self.assertEqual(404, self.editor.post(self.url + "/grant", data=data).status_code)
        self.assertEqual(403, self.owner.post(self.url + "/grant", data=data,
                                             headers={"origin": "https://other.example.org"}).status_code)
        self.assertEqual(404, self.outside.get(self.url).status_code)
        self.grant(self.owner, "learn", creator=self.editor, url=second)
        self.assertEqual(200, self.owner.get(second).status_code)

    def test_rejoining_does_not_restore_incoming_or_outgoing_access(self):
        self.grant(self.editor, "edit")
        other = self.create(self.editor, "Other")
        self.grant(self.reader, "learn", creator=self.editor, url=other)
        self.conn.execute("UPDATE app_memberships SET status='inactive' WHERE user_id=?", (self.editor.uid,))
        self.db._commit()
        self.assertEqual(404, self.editor.get(HOME).status_code)
        self.conn.execute("UPDATE app_memberships SET status='active' WHERE user_id=?", (self.editor.uid,))
        self.db._commit()
        self.assertEqual(404, self.editor.get(self.url).status_code)
        self.assertEqual(404, self.reader.get(other).status_code)
        self.assertEqual(200, self.editor.get(other).status_code)

    def save(self, client=None, url=None, status=303, **changes):
        data = dict(base=0, lesson="New lesson", assignment="Try this", rubric="First\nSecond",
                    model_answer="Example", author=self.outside.uid)
        response = (client or self.owner).post((url or self.url) + "/save", data=data | changes)
        self.assertEqual(status, response.status_code, response.text[:250])
        return response

    def latest(self):
        return self.conn.execute("SELECT * FROM academy_class_revisions ORDER BY id DESC LIMIT 1").fetchone()

    def test_stale_edits_removals_and_retries_keep_both_versions(self):
        self.grant(self.editor, "edit")
        self.save()
        first = self.latest()
        unit = first["unit"]
        self.save(self.editor, base=first["id"], unit=unit, lesson="Revised text")
        second = self.latest()
        self.assertEqual((first["id"], self.editor.uid, "Edited lesson"),
                         (second["parent"], second["author"], second["changes"]))
        proposed = dict(base=first["id"], unit=unit, lesson="Other </textarea><script>draft</script>")
        conflict = self.save(status=409, **proposed)
        for text in ("Revised text", "Other &lt;", "editor", "Save reconciled", 'name="base" value="2"'):
            self.assertIn(text, conflict.text)
        self.assertNotIn("<script>draft", conflict.text)
        self.assertEqual(second["id"], self.latest()["id"])
        self.save(self.editor, base=second["id"], unit=unit, remove=True)
        proposed["base"] = second["id"]
        self.assertIn("was removed", self.save(status=409, **proposed).text)
        self.assertIn("Removed lesson", self.latest()["changes"])
        self.save(base=self.latest()["id"], unit=unit, lesson="Combined")
        self.assertEqual(unit, self.latest()["unit"])
        self.assertEqual(self.owner.uid, self.latest()["author"])
        self.assertIn("Combined", self.editor.get(self.url).text)
        self.save(url=self.create(self.owner, "Another"), status=404, **proposed)
        self.grant(self.editor, previous=1)
        self.save(self.editor, status=404, **proposed)
        self.assertEqual(4, self.latest()["id"])

    def test_concurrent_writers_advance_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.grant(self.editor, "edit")
        barrier = Barrier(2)

        def write(client):
            barrier.wait(timeout=5)
            return client.post(self.url + "/save", data=dict(base=0, lesson=client.email,
                assignment="Try", rubric="A\nB", model_answer="Example")).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual([303, 409], sorted(pool.map(write, (self.owner, self.editor))))
        self.assertEqual(1, self.latest()["id"])

    def review(self, revision, reviewer=None, decision="approve", status=303):
        page = (reviewer or self.reviewer).post(self.url + "/review", data=dict(
            revision=revision, reviewer=self.outside.uid, decision=decision, reason="Checked claims and rubric"))
        self.assertEqual(status, page.status_code, page.text[:250])

    def publish(self, revision, publisher=None, status=303):
        page = (publisher or self.owner).post(self.url + "/publish", data=dict(revision=revision))
        self.assertEqual(status, page.status_code, page.text[:250])

    def test_review_excludes_all_contributors_and_expires_on_edit(self):
        self.grant(self.editor, "edit", "review")
        self.grant(self.reviewer, "review")
        self.grant(self.reader, "publish")
        self.save()
        unit = self.latest()["unit"]
        self.save(self.editor, base=1, unit=unit, rubric="Check A\nCheck B")
        self.review(2, self.editor, status=404)
        self.review(2, self.owner, status=404)
        self.review(2, self.reader, status=404)
        self.review(2, self.outside, status=404)
        self.publish(2, status=409)
        self.assertIn("Approve revision 2", self.reviewer.get(self.url).text)
        self.review(2)
        self.publish(2, self.reviewer, status=404)
        self.publish(2, self.editor, status=404)
        self.review(2, decision="reject")
        self.publish(2, self.reader, status=409)
        self.review(2)
        self.assertIn("Publish revision 2", self.reader.get(self.url).text)
        self.save(base=2, unit=unit, assignment="New challenge")
        self.publish(2, status=409)
        self.review(2, status=409)
        self.publish(3, status=409)
        self.review(3)
        self.publish(3, self.reader)
        self.publish(3, status=409)
        row = self.conn.execute("""SELECT * FROM academy_class_releases p
            JOIN academy_class_reviews r ON r.id=p.review_id""").fetchone()
        self.assertEqual((3, self.reader.uid, self.reviewer.uid), (row["revision"], row["publisher"], row["reviewer"]))
        self.save(base=3, unit=unit, assignment="Another challenge")
        self.assertIn("New challenge", self.editor.get(self.url).text)
        self.review(4, self.editor)
        self.grant(self.editor, previous=1)
        self.grant(self.editor, "review")
        self.publish(4, status=409)
        self.assertEqual(3, self.conn.execute("SELECT published FROM academy_classes").fetchone()[0])
        self.review(4, self.editor)
        self.publish(4)
        self.assertEqual(2, self.conn.execute("SELECT count(*) FROM academy_class_releases").fetchone()[0])
