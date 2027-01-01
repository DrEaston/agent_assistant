"""Studio #489. Exercise the storage boundary without granting any real account access."""

import unittest
from contextlib import contextmanager

from apps.assistant.repos import Repos
from apps.issues.store import StudioStore
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


@contextmanager
def signed_in(user_id):
    token = set_current_user_id(user_id)
    try:
        yield
    finally:
        reset_current_user_id(token)


class ProjectAccessTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.init()
        self.conn = self.db.connect()
        self.addCleanup(self.conn.close)
        self.studio = StudioStore(self.db)
        self.owner = self.db.create_user("owner@example.org", "Owner", "x", role="admin")
        self.partner = self.db.create_user("editor@example.org", "Editor", "x", role="development_partner")
        self.other = self.db.create_user("other@example.org", "Other", "x", role="development_partner")
        self.outsider = self.db.create_user("visitor@example.org", "Visitor", "x")
        with signed_in(self.owner):
            self.project = self.db.add_project("Synthetic", "Private description")
            self.private = self.db.add_project("Unshared")
        self.invites = Invitations(self.db)

    def enroll(self, user_id, app="development_partner"):
        self.invites._conn()
        membership = self.conn.execute("""
            INSERT INTO app_memberships(app, normalized_email, user_id, created_at, activated_at)
            SELECT ?, email, id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP FROM users WHERE id = ?
        """, (app, user_id)).lastrowid
        self.db._commit()
        return membership

    def grant(self, project=None, owner=None, recipient=None, permission="development_partner"):
        # Synthetic stand-in for the separately gated preview and confirmation in #496.
        grant = self.conn.execute("""
            INSERT INTO project_shares(project_id, owner_user_id, shared_with_user_id, permission)
            VALUES (?, ?, ?, ?)
        """, (project or self.project, owner or self.owner, recipient or self.partner, permission)).lastrowid
        self.db._commit()
        return grant

    def space(self, grant, project=None):
        return self.studio.project_workspace(project or self.project, grant)

    def assert_denied(self, space):
        for action in (space.permissions, space.items, lambda: space.add("task", "blocked"),
                       lambda: space.edit(1, 1, "blocked"), space.revoke):
            with self.assertRaises(PermissionError):
                action()

    def test_lazy_migration_preserves_owner_project_session_and_legacy_shares(self):
        self.db.create_session(self.owner, "synthetic-session", "2099-01-01T00:00:00")
        view = self.grant(permission="view")
        edit = self.grant(project=self.private, permission="edit")
        before = [tuple(r) for r in self.conn.execute("SELECT * FROM project_shares ORDER BY id")]
        with signed_in(self.owner):
            self.assert_denied(self.space(view))
            self.assert_denied(self.space(edit, self.private))
            self.assertEqual("Private description", self.db.get_project_by_id(self.project)["description"])
        self.enroll(self.partner)
        with signed_in(self.partner):
            self.assert_denied(self.space(view))
            self.assert_denied(self.space(edit, self.private))
        self.assertEqual(before, [tuple(r) for r in self.conn.execute("SELECT * FROM project_shares ORDER BY id")])
        self.assertEqual(self.owner, self.db.get_session_user("synthetic-session", "2027-01-01")["id"])
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM studio_shared_items").fetchone()[0])

    def test_explicit_copy_only_and_no_release_or_queue_privileges(self):
        self.enroll(self.partner)
        grant = self.grant()
        with signed_in(self.owner):
            space = self.space(grant)
            self.assertEqual([], space.items())
            self.assertEqual({"read", "edit", "propose", "review", "priority", "revoke"}, space.permissions())
            item = space.add("draft", "Proposal")
            review = space.add("review", "Feedback")
        with signed_in(self.partner):
            space = self.space(grant)
            self.assertEqual({"read", "edit", "propose", "review"}, space.permissions())
            self.assertNotIn("Private description", repr(space.items()))
            self.assertEqual(2, space.edit(item, 1, "Revision"))
            with self.assertRaises(PermissionError):
                space.edit(item, 1, "Stale")
            with self.assertRaises(PermissionError):
                space.edit(review, 1, "Forged")
            with self.assertRaises(PermissionError):
                space.revoke()
            with self.assertRaises(ValueError):
                space.add("build", "Queue this")
        with signed_in(self.owner):
            row = self.space(grant).items()[0]
            self.assertEqual((self.owner, self.partner, "Revision"),
                             (row["author_id"], row["updated_by"], row["body"]))
            self.assertEqual("Private description", self.db.get_project_by_id(self.project)["description"])
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM app_feedback_reports").fetchone()[0])

    def test_mismatched_actor_project_or_recipient_and_foreign_item(self):
        self.enroll(self.partner)
        self.enroll(self.other)
        grant = self.grant()
        second = self.grant(recipient=self.other)
        with signed_in(self.partner):
            saved = self.space(grant)
            item = saved.add("artifact", "First copy")
            self.assert_denied(self.space(grant, self.private))
            self.assert_denied(self.space(second))
        for actor in (self.other, self.outsider, self.owner):
            with signed_in(actor):
                self.assert_denied(saved)
                if actor != self.owner:
                    self.assert_denied(self.space(grant))
        with signed_in(self.other):
            self.assertEqual([], self.space(second).items())
            with self.assertRaises(PermissionError):
                self.space(second).edit(item, 1, "Wrong copy")
        with signed_in(None), self.assertRaises(PermissionError):
            self.space(grant)

    def test_partner_can_own_and_admin_has_no_override(self):
        self.enroll(self.partner)
        self.enroll(self.other)
        with signed_in(self.partner):
            project = self.db.add_project("Partner owned")
            grant = self.grant(project, self.partner, self.owner)
            hidden = self.grant(project, self.partner, self.other)
            self.assertIn("priority", self.space(grant, project).permissions())
        with signed_in(self.owner):
            self.assertNotIn("priority", self.space(grant, project).permissions())
            self.assert_denied(self.space(hidden, project))
            with self.assertRaises(PermissionError):
                self.space(grant, project).revoke()
        with signed_in(self.partner):
            self.space(grant, project).revoke()
            self.assert_denied(self.space(grant, project))
            self.assertEqual([], self.space(hidden, project).items())

    def test_role_alone_wrong_app_wrong_email_disabled_account_or_wrong_owner(self):
        grant = self.grant()
        self.enroll(self.partner, "kitchen")
        with signed_in(self.partner):
            self.assert_denied(self.space(grant))
            self.enroll(self.partner)
            self.conn.execute("UPDATE app_memberships SET normalized_email='wrong@example.org'")
            self.assert_denied(self.space(grant))
        self.enroll(self.other)
        wrong = self.grant(self.private, self.other, self.owner)
        with signed_in(self.owner):
            self.assert_denied(self.space(wrong, self.private))
        active = self.grant(recipient=self.other)
        with signed_in(self.other):
            self.assertEqual([], self.space(active).items())
            self.conn.execute("UPDATE users SET status='disabled' WHERE id=?", (self.owner,))
            self.assert_denied(self.space(active))

    def test_revocation_and_regrant_do_not_reopen_old_work(self):
        membership = self.enroll(self.partner)
        grant = self.grant()
        with signed_in(self.partner):
            old = self.space(grant)
            old.add("task", "First share")
            self.invites.deactivate(membership)
            self.assert_denied(old)
            self.conn.execute("UPDATE app_memberships SET status='active' WHERE id=?", (membership,))
            self.assert_denied(old)
        with signed_in(self.owner):
            self.db.unshare_project(self.project, self.partner)
            fresh = self.grant()
            self.assertEqual([], self.space(fresh).items())
            self.space(fresh).revoke()
            self.assert_denied(self.space(fresh))
        with signed_in(self.partner):
            self.assert_denied(old)
            self.assert_denied(self.space(fresh))

    def test_research_and_transferred_projects_are_closed(self):
        self.enroll(self.partner)
        with signed_in(self.owner):
            research = self.db.add_project("Private research", project_type="research")
            self.assert_denied(self.space(self.grant(research), research))
            space = self.space(self.grant())
            space.add("task", "Shared")
            for owner in (self.outsider, self.owner):
                self.conn.execute("UPDATE projects SET user_id=? WHERE id=?", (owner, self.project))
                self.assert_denied(space)

    def test_moving_to_a_pc_closes_shared_access_but_owner_can_still_revoke(self):
        self.enroll(self.partner)
        grant = self.grant()
        with signed_in(self.partner):
            space = self.space(grant)
            space.add("task", "Shared before moving")
        with signed_in(self.owner):
            Repos(self.db).set_lives_in(self.project, "local:synthetic")
        with signed_in(self.partner):
            self.assert_denied(space)
        with signed_in(self.owner):
            self.space(grant).revoke()

    def test_reactivated_account_cannot_recover_old_items_or_trigger_backup(self):
        self.enroll(self.partner)
        grant = self.grant()
        with signed_in(self.partner):
            space = self.space(grant)
            space.add("comment", "Before deactivation")
            for status in ("disabled", "active"):
                self.conn.execute("UPDATE users SET status=? WHERE id=?", (status, self.partner))
                self.db._commit()
            backups = []
            self.db.after_commit = lambda: backups.append(True)
            self.assert_denied(space)
            self.assertEqual([], backups)
            self.assertFalse(self.conn.in_transaction)
