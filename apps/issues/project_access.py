"""Studio-only collaboration on a reviewed copy, never on private project rows.

#496 owns creation of a fresh project_shares row after preview. This store only
consumes grants. Never create one via the legacy Assistant sharing endpoint.
"""

from core.invitations import Invitations
from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_retired_shares (
    share_id INTEGER PRIMARY KEY,
    retired_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_shared_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    share_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('task', 'draft', 'comment', 'artifact', 'review')),
    body TEXT NOT NULL,
    report_item_id INTEGER,
    author_id INTEGER NOT NULL,
    updated_by INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS studio_shared_items_space ON studio_shared_items(share_id, id);

-- No backfill. A household membership or a legacy share never counts.
CREATE VIEW IF NOT EXISTS studio_project_accounts AS
    SELECT u.id, u.role FROM users u
    WHERE u.status = 'active' AND (
        u.role = 'admin' OR (u.role = 'development_partner' AND EXISTS (
            SELECT 1 FROM app_memberships m
            WHERE m.user_id = u.id AND m.app = 'development_partner'
              AND m.status = 'active' AND m.normalized_email = lower(trim(u.email))
        ))
    );
CREATE VIEW IF NOT EXISTS studio_project_spaces AS
    SELECT s.id AS share_id, s.project_id, s.owner_user_id, s.shared_with_user_id
    FROM project_shares s
    JOIN projects p ON p.id = s.project_id AND p.user_id = s.owner_user_id
    JOIN studio_project_accounts a ON a.id = s.owner_user_id
    JOIN studio_project_accounts b ON b.id = s.shared_with_user_id
    WHERE s.permission = 'development_partner' AND a.id <> b.id
      AND (a.role = 'development_partner' OR b.role = 'development_partner')
      AND p.status = 'active' AND p.project_type IN ('general', 'technical')
      AND NOT EXISTS (SELECT 1 FROM studio_retired_shares r WHERE r.share_id = s.id);

-- A later reactivation or reassignment must never reopen the old copy.
CREATE TRIGGER IF NOT EXISTS studio_end_membership
AFTER UPDATE OF status, user_id, app, normalized_email ON app_memberships
WHEN OLD.app = 'development_partner' AND
    (NEW.status <> 'active' OR NEW.user_id <> OLD.user_id OR NEW.app <> OLD.app
     OR NEW.normalized_email <> OLD.normalized_email)
BEGIN
    INSERT OR IGNORE INTO studio_retired_shares(share_id)
    SELECT id FROM project_shares WHERE permission = 'development_partner'
      AND (owner_user_id = OLD.user_id OR shared_with_user_id = OLD.user_id);
END;
CREATE TRIGGER IF NOT EXISTS studio_remove_membership
AFTER DELETE ON app_memberships WHEN OLD.app = 'development_partner'
BEGIN
    INSERT OR IGNORE INTO studio_retired_shares(share_id)
    SELECT id FROM project_shares WHERE permission = 'development_partner'
      AND (owner_user_id = OLD.user_id OR shared_with_user_id = OLD.user_id);
END;
CREATE TRIGGER IF NOT EXISTS studio_change_share
AFTER UPDATE ON project_shares WHEN OLD.permission = 'development_partner'
BEGIN
    INSERT OR IGNORE INTO studio_retired_shares(share_id) VALUES (OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS studio_change_account
AFTER UPDATE OF role, status, email ON users
WHEN NEW.role IS NOT OLD.role OR NEW.status IS NOT OLD.status OR NEW.email IS NOT OLD.email
BEGIN
    INSERT OR IGNORE INTO studio_retired_shares(share_id)
    SELECT id FROM project_shares WHERE permission = 'development_partner'
      AND (owner_user_id = OLD.id OR shared_with_user_id = OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS studio_transfer_project
AFTER UPDATE OF user_id ON projects WHEN NEW.user_id IS NOT OLD.user_id
BEGIN
    INSERT OR IGNORE INTO studio_retired_shares(share_id)
    SELECT id FROM project_shares WHERE project_id = OLD.id AND permission = 'development_partner';
END;
"""

# Include this predicate in the actual read/write statement. A previous permission
# check, or a workspace object handed to a different request, isn't authority.
_SCOPE = """
    SELECT share_id, owner_user_id FROM studio_project_spaces AS space
    WHERE share_id = :share AND project_id = :project
      AND :actor IN (owner_user_id, shared_with_user_id)
"""


def _upgrade_items(conn):
    if "report_item_id" not in {row[1] for row in conn.execute("PRAGMA table_info(studio_shared_items)")}:
        conn.execute("ALTER TABLE studio_shared_items ADD COLUMN report_item_id INTEGER")


def initialize(db):
    Invitations(db)._conn()
    return db.run_schema_once("studio_project_access", SCHEMA, _upgrade_items)


class ProjectWorkspace:
    """One recipient's shared version of a project, bound to the request actor."""

    def __init__(self, db, project_id, share_id):
        self.db = db
        self.project_id = project_id
        self.share_id = share_id
        self.actor = get_current_user_id()
        self._params()
        initialize(db)

    def _params(self):
        if (any(type(value) is not int or value <= 0 for value in
                (self.actor, self.project_id, self.share_id))
                or get_current_user_id() != self.actor):
            raise PermissionError("Shared project unavailable")
        return {"actor": self.actor, "project": self.project_id, "share": self.share_id}

    def _scope(self):
        # Assistant creates its home table lazily. Until then all projects are local
        # to the site. Never authorize a PC repository through a stale site grant.
        if self.db.connect().execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_project_home'"
        ).fetchone():
            return _SCOPE + """
                AND NOT EXISTS (
                    SELECT 1 FROM assistant_project_home h
                    WHERE h.project_id = space.project_id AND h.user_id = space.owner_user_id
                      AND h.lives_in LIKE 'local:%'
                )
            """
        return _SCOPE

    def permissions(self):
        row = self.db.connect().execute(self._scope(), self._params()).fetchone()
        if not row:
            raise PermissionError("Shared project unavailable")
        allowed = {"read", "edit", "propose", "review"}
        if row["owner_user_id"] == self.actor:
            allowed.update({"priority", "revoke"})
        return frozenset(allowed)

    def items(self):
        rows = self.db.connect().execute(f"""
            SELECT i.id, i.kind, i.body, i.author_id, i.updated_by, i.revision, i.report_item_id
            FROM ({self._scope()}) s LEFT JOIN studio_shared_items i ON i.share_id = s.share_id
            ORDER BY i.id
        """, self._params()).fetchall()
        if not rows:
            raise PermissionError("Shared project unavailable")
        return [dict(row) for row in rows if row["id"] is not None]

    def _write(self, sql, **values):
        with self.db._write_lock:
            conn = self.db.connect()
            pending = conn.in_transaction
            rows = conn.execute(sql, {**self._params(), **values}).fetchall()
            if not rows:
                if not pending:
                    conn.rollback()
                raise PermissionError("Shared project unavailable or changed")
            self.db._commit()
        return rows[0][0]

    def priority(self, score):
        if score not in range(1, 6):
            raise ValueError("Choose a priority from 1 to 5.")
        self._write(f"""
            UPDATE projects SET priority_score=:score, updated_at=CURRENT_TIMESTAMP
            WHERE id=:project AND user_id=:actor AND EXISTS (SELECT 1 FROM ({self._scope()}))
            RETURNING id
        """, score=score)

    def add(self, kind, body, report=None):
        if kind not in ("task", "draft", "comment", "artifact", "review"):
            raise ValueError("Unknown shared item kind")
        return self._write(f"""
            INSERT INTO studio_shared_items(share_id, kind, body, author_id, updated_by, report_item_id)
            SELECT share_id, :kind, :body, :actor, :actor, :report FROM ({self._scope()})
            WHERE :report IS NULL OR (:kind='comment' AND EXISTS (
                SELECT 1 FROM studio_shared_items WHERE id=:report AND share_id=:share AND kind='draft'
            ))
            RETURNING id
        """, kind=kind, body=body, report=report)

    def edit(self, item_id, revision, body):
        """Require the revision seen by the editor. Only authors change their own remarks."""
        return self._write(f"""
            UPDATE studio_shared_items SET body = :body, updated_by = :actor, revision = revision + 1
            WHERE id = :item AND revision = :revision
              AND (kind NOT IN ('review', 'comment') OR author_id = :actor)
              AND share_id IN (SELECT share_id FROM ({self._scope()}))
            RETURNING revision
        """, item=item_id, revision=revision, body=body)

    def revoke(self):
        """End only this exact grant. Re-sharing creates a new space with a new ID."""
        self._write(f"""
            DELETE FROM project_shares WHERE id IN (
                SELECT share_id FROM ({_SCOPE}) WHERE owner_user_id = :actor
            ) RETURNING id
        """)
