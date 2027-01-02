"""Owner previews and one-use grants for Studio's isolated project copies."""

import hashlib
import json
import secrets

from core.invitations import PARTNER
from database import get_current_user_id
from .project_access import ProjectWorkspace, initialize

KINDS = {"task": "Backlog task", "draft": "Studio report draft", "comment": "Comment",
         "artifact": "Shared note or document", "review": "Code review note"}

SHARING = """
CREATE TABLE IF NOT EXISTS studio_share_previews (
    owner INTEGER NOT NULL, project INTEGER NOT NULL, recipient INTEGER NOT NULL,
    token TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(owner, project, recipient)
);
CREATE TABLE IF NOT EXISTS studio_share_titles (
    share_id INTEGER PRIMARY KEY, title TEXT NOT NULL
);
"""


class PreviewChanged(ValueError):
    pass


class Sharing:
    def __init__(self, store):
        self.db = store.db
        self.actor = get_current_user_id()
        if not self.actor:
            raise PermissionError
        self.conn = initialize(self.db)
        self.db.run_schema_once("studio_sharing", SHARING)
        row = self.conn.execute("SELECT role FROM studio_project_accounts WHERE id=?", (self.actor,)).fetchone()
        if not row:
            raise PermissionError
        self.owner = row["role"] == "admin"
        if self.owner:
            store._conn()  # Includes the list of deleted reports.

    def _table(self, name):
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()

    def _local(self, project):
        return self._table("assistant_project_home") and self.conn.execute(
            "SELECT 1 FROM assistant_project_home WHERE user_id=? AND project_id=? AND lives_in LIKE 'local:%'",
            (self.actor, project)).fetchone()

    def project(self, project):
        row = self.conn.execute("""
            SELECT p.id, p.name FROM projects p JOIN studio_project_accounts a ON p.user_id=a.id
            WHERE p.id=? AND p.user_id=? AND a.role='admin' AND p.status='active'
              AND p.project_type IN ('technical','general')
        """, (project, self.actor)).fetchone()
        if not row or self.actor != get_current_user_id() or self._local(project):
            raise PermissionError
        return dict(row)

    def recipients(self, project):
        self.project(project)
        return [dict(r) for r in self.conn.execute("""
            SELECT u.id, u.display_name, u.email, max(i.id) AS invitation
            FROM studio_project_accounts a JOIN users u ON u.id=a.id
            JOIN named_invitations i ON i.accepted_user_id=u.id AND i.normalized_email=lower(trim(u.email))
            WHERE a.role=? AND i.app=? AND i.inviter_user_id=? AND i.accepted_at<>'' AND i.revoked_at=''
              AND NOT EXISTS (SELECT 1 FROM studio_project_spaces s
                              WHERE s.project_id=? AND s.shared_with_user_id=u.id)
            GROUP BY u.id ORDER BY u.display_name
        """, (PARTNER, PARTNER, self.actor, project))]

    def spaces(self):
        if get_current_user_id() != self.actor:
            raise PermissionError
        rows = self.conn.execute("""
            SELECT s.project_id, s.share_id, t.title, s.owner_user_id,
                   CASE WHEN s.owner_user_id=? THEN u.display_name END AS recipient
            FROM studio_project_spaces s JOIN studio_share_titles t ON t.share_id=s.share_id
            JOIN users u ON u.id=s.shared_with_user_id
            WHERE ? IN (s.owner_user_id,s.shared_with_user_id) ORDER BY t.title
        """, (self.actor, self.actor))
        for row in rows:
            try:
                ProjectWorkspace(self.db, row["project_id"], row["share_id"]).permissions()
            except PermissionError:
                if row["owner_user_id"] == self.actor:
                    yield dict(row, closed=True)  # A move to a local repo must still allow revocation.
                continue
            yield dict(row, closed=False)

    def _snapshot(self, project, recipient):
        target = next((r for r in self.recipients(project) if r["id"] == recipient), None)
        if not target:
            raise PermissionError
        items = []

        def collect(kind, sql):
            for row in self.conn.execute(sql, {"project": project, "owner": self.actor}):
                if row[0] and row[0].strip():
                    items.append((kind, row[0]))

        collect("task", """SELECT action FROM recommended_actions WHERE project_id=:project
                           AND status='open' ORDER BY id""")
        # Older generated entries predate source_build_id. Match their known formats too.
        notes = """SELECT content FROM notes WHERE project_id=:project AND source_build_id IS NULL
                   AND lower(trim(content)) NOT LIKE 'claude:%'
                   AND lower(trim(content)) NOT LIKE 'claude asked:%'
                   AND lower(trim(content)) NOT LIKE 'from a claude chat,%'
                   AND lower(trim(content)) NOT LIKE 'research review answers from %'
                   AND lower(trim(content)) NOT LIKE 'research summary improvement request%'
                   AND lower(trim(content)) NOT LIKE 'builds can''t run in %'
                   AND lower(content) NOT LIKE '%(lab run %'"""
        if self._table("assistant_repo_activity"):
            notes += " AND NOT EXISTS (SELECT 1 FROM assistant_repo_activity WHERE note_id=notes.id)"
        # A reviewed project note is editable by both people. Remarks stay author-only.
        collect("artifact", notes + " ORDER BY id")
        collect("artifact", """SELECT title || char(10) || content_markdown FROM project_artifacts
                               WHERE project_id=:project AND artifact_type IN ('report','document','note')
                               ORDER BY id""")
        collect("draft", """SELECT title || char(10) || raw_feedback FROM app_feedback_reports r
                            WHERE destination_project_id=:project AND user_id=:owner
                            AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id=r.id)
                            ORDER BY id""")
        snapshot = {"project": self.project(project), "target": target, "entries": items}
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        return snapshot, digest

    def preview(self, project, recipient):
        snapshot, digest = self._snapshot(project, recipient)
        token = secrets.token_urlsafe(32)
        self.conn.execute("""INSERT OR REPLACE INTO studio_share_previews
            (owner,project,recipient,token,fingerprint) VALUES (?,?,?,?,?)""",
                          (self.actor, project, recipient, token, digest))
        self.db._commit()
        return dict(snapshot, token=token)

    def confirm(self, project, recipient, token):
        # Copy the freshly checked server data, never form-supplied item IDs or text.
        with self.db._write_lock:
            conn = self.conn
            if conn.in_transaction:
                raise PreviewChanged
            conn.execute("BEGIN IMMEDIATE")
            try:
                snapshot, digest = self._snapshot(project, recipient)
                if not conn.execute("""DELETE FROM studio_share_previews WHERE owner=? AND project=?
                        AND recipient=? AND token=? AND fingerprint=? AND created_at>datetime('now','-15 minutes')""",
                        (self.actor, project, recipient, token, digest)).rowcount:
                    raise PreviewChanged
                # A retired grant can never become active again. Leave its attributed items intact.
                conn.execute("""DELETE FROM project_shares WHERE project_id=? AND shared_with_user_id=?
                             AND permission=? AND id IN (SELECT share_id FROM studio_retired_shares)""",
                             (project, recipient, PARTNER))
                grant = conn.execute("""INSERT OR IGNORE INTO project_shares
                    (project_id,owner_user_id,shared_with_user_id,permission) VALUES (?,?,?,?) RETURNING id""",
                    (project, self.actor, recipient, PARTNER)).fetchone()
                if not grant:
                    raise PreviewChanged
                share = grant[0]
                ProjectWorkspace(self.db, project, share).permissions()
                conn.execute("INSERT INTO studio_share_titles VALUES (?,?)", (share, snapshot["project"]["name"]))
                conn.executemany("""INSERT INTO studio_shared_items(share_id,kind,body,author_id,updated_by)
                                    VALUES (?,?,?,?,?)""", ((share, k, body, self.actor, self.actor)
                                                            for k, body in snapshot["entries"]))
                self.db._commit()
                return share
            except Exception:
                conn.rollback()
                raise
