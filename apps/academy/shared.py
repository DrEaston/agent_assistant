"""Private Academy classes. All authority comes from the signed-in account."""
import json
from contextlib import contextmanager
from uuid import uuid4

from core.invitations import Invitations, normalize_email
from database import Database, get_current_user_id

RIGHTS = ("learn", "edit", "review", "publish")
FIELDS = {"lesson": 12000, "assignment": 3000, "rubric": 1600, "model_answer": 1200}
SCHEMA = """
CREATE TABLE IF NOT EXISTS academy_classes (
    id INTEGER PRIMARY KEY, creator INTEGER NOT NULL, title TEXT NOT NULL,
    draft INTEGER, published INTEGER);
CREATE TABLE IF NOT EXISTS academy_class_revisions (
    id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, parent INTEGER,
    author INTEGER NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    unit TEXT NOT NULL, changes TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS academy_class_history ON academy_class_revisions(class_id,id);
CREATE TABLE IF NOT EXISTS academy_class_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT, class_id INTEGER NOT NULL, member INTEGER NOT NULL,
    learn INTEGER NOT NULL, edit INTEGER NOT NULL, review INTEGER NOT NULL, publish INTEGER NOT NULL,
    UNIQUE(class_id, member));
CREATE VIEW IF NOT EXISTS academy_class_accounts AS
    SELECT u.id, u.display_name, u.email FROM users u WHERE u.status='active' AND (
        (u.role='admin' AND u.id=(SELECT min(id) FROM users WHERE role='admin')) OR
        (u.role='development_partner' AND EXISTS (
            SELECT 1 FROM app_memberships m WHERE m.user_id=u.id AND m.app='development_partner'
                AND m.status='active' AND m.normalized_email=lower(trim(u.email)))));
CREATE VIEW IF NOT EXISTS academy_class_access AS
    SELECT c.*, a.id actor, g.id grant_id, g.learn, g.edit, g.review, g.publish
    FROM academy_classes c JOIN academy_class_accounts owner ON owner.id=c.creator
    JOIN academy_class_accounts a
    LEFT JOIN academy_class_grants g ON g.class_id=c.id AND g.member=a.id
    WHERE c.creator=a.id OR g.id IS NOT NULL;

-- Retire both incoming and outgoing grants even if the same account later rejoins.
CREATE TRIGGER IF NOT EXISTS academy_partner_changed
AFTER UPDATE OF status, user_id, app, normalized_email ON app_memberships
WHEN OLD.app='development_partner' AND (NEW.status!='active' OR NEW.user_id!=OLD.user_id
    OR NEW.app!=OLD.app OR NEW.normalized_email!=OLD.normalized_email)
BEGIN
    DELETE FROM academy_class_grants WHERE member=OLD.user_id OR
        class_id IN (SELECT id FROM academy_classes WHERE creator=OLD.user_id);
END;
CREATE TRIGGER IF NOT EXISTS academy_partner_removed
AFTER DELETE ON app_memberships WHEN OLD.app='development_partner'
BEGIN
    DELETE FROM academy_class_grants WHERE member=OLD.user_id OR
        class_id IN (SELECT id FROM academy_classes WHERE creator=OLD.user_id);
END;
CREATE TRIGGER IF NOT EXISTS academy_account_changed
AFTER UPDATE OF role, status, email ON users
WHEN NEW.role IS NOT OLD.role OR NEW.status IS NOT OLD.status OR NEW.email IS NOT OLD.email
BEGIN
    DELETE FROM academy_class_grants WHERE member=OLD.id OR
        class_id IN (SELECT id FROM academy_classes WHERE creator=OLD.id);
END;
"""


class Changed(Exception):
    """The submitted operation no longer applies to this version."""


@contextmanager
def transaction(db, write=False):
    # Other apps use executescript on the shared connection, which can commit
    # another thread's transaction. Isolate file-backed work on its own connection.
    with db._write_lock:
        Invitations(db)._conn()
        db.run_schema_once("academy_shared", SCHEMA)
    local = db
    if db.db_path != ":memory:":
        local = Database(db.db_path)
        local.after_commit = db.after_commit
    with local._write_lock:
        conn = local.connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield Classes(conn)
            if write:
                local._commit()
        finally:
            if conn.in_transaction:
                conn.rollback()
            if local is not db:
                conn.close()


def checked(text, limit):
    if not text.strip() or len(text) > limit:
        raise ValueError("Check the length of each field and fill in all required fields.")
    return text.strip()


class Classes:
    """A request-scoped view within one read snapshot or write transaction."""

    def __init__(self, conn):
        self.conn = conn
        self.uid = get_current_user_id()
        if not conn.execute("SELECT 1 FROM academy_class_accounts WHERE id=?", (self.uid,)).fetchone():
            raise PermissionError

    def catalog(self):
        return self.conn.execute("""SELECT id, title, creator, learn, edit, review, publish
            FROM academy_class_access WHERE actor=? ORDER BY title, id""", (self.uid,)).fetchall()

    def create(self, title):
        return self.conn.execute("INSERT INTO academy_classes(creator,title) VALUES (?,?)",
                                 (self.uid, checked(title, 120))).lastrowid

    def access(self, cid, right=None):
        row = self.conn.execute("SELECT * FROM academy_class_access WHERE id=? AND actor=?",
                                (cid, self.uid)).fetchone()
        if not row:
            raise PermissionError
        owner = row["creator"] == self.uid
        if right and not (owner or (right in RIGHTS and row[right])):
            raise PermissionError
        return dict(row, owner=owner, rights=[r for r in RIGHTS if owner or row[r]])

    def grant(self, cid, email, rights, previous):
        self.access(cid, "owner")
        target = self.conn.execute("SELECT id FROM academy_class_accounts WHERE lower(trim(email))=?",
                                   (normalize_email(email),)).fetchone()
        if not target or target["id"] == self.uid or not set(rights).issubset(RIGHTS):
            raise ValueError("Choose another active Development Partner or the site owner.")
        member = target["id"]
        if previous:
            if not self.conn.execute("""DELETE FROM academy_class_grants
                    WHERE class_id=? AND member=? AND id=?""", (cid, member, previous)).rowcount:
                raise Changed
        elif not rights:
            raise ValueError("Choose at least one permission.")
        if rights and not self.conn.execute("""INSERT OR IGNORE INTO academy_class_grants
                (class_id,member,learn,edit,review,publish) VALUES (?,?,?,?,?,?)""",
                (cid, member, *(r in rights for r in RIGHTS))).rowcount:
            raise Changed

    def workspace(self, cid):
        course = self.access(cid)
        view = {"course": course}
        if course["owner"]:
            view["members"] = self.conn.execute("""SELECT g.*, a.email, a.display_name
                FROM academy_class_grants g JOIN academy_class_accounts a ON a.id=g.member
                WHERE g.class_id=? ORDER BY g.id""", (cid,)).fetchall()
        if set(course["rights"]) & {"edit", "publish", "review"}:
            view["draft"] = self.snapshot(cid, course["draft"])
            view["history"] = self.history(cid)
        return view

    def snapshot(self, cid, revision):
        if not revision:
            return {}
        row = self.conn.execute("SELECT content FROM academy_class_revisions WHERE class_id=? AND id=?",
                                (cid, revision)).fetchone()
        if not row:
            raise PermissionError
        return json.loads(row["content"])

    def history(self, cid, since=0):
        return self.conn.execute("""SELECT r.id, r.unit, r.created, r.changes, r.author, u.display_name
            FROM academy_class_revisions r JOIN users u ON u.id=r.author
            WHERE r.class_id=? AND r.id>? ORDER BY r.id DESC""", (cid, since)).fetchall()

    def save(self, cid, base, unit, fields, remove=False):
        course = self.access(cid, "edit")
        content = self.snapshot(cid, base)
        if (unit and unit not in content) or (remove and not content.get(unit)):
            raise PermissionError
        # A stable unit key identifies its lesson, assignment and rubric across
        # snapshots. Keep a tombstone so a concurrent edit can restore a removal.
        old = content.get(unit)
        if base != (course["draft"] or 0):
            return dict(unit=unit, submitted=fields, remove=remove)
        if remove:
            changes = "Removed lesson, assignment and rubric"
            value = None
        else:
            value = {key: checked(fields[key], limit) for key, limit in FIELDS.items()}
            criteria = [line.strip() for line in value["rubric"].splitlines() if line.strip()]
            if not 2 <= len(criteria) <= 6 or len(set(criteria)) != len(criteria) or any(
                    len(line) > 240 for line in criteria):
                raise ValueError("Use 2 to 6 distinct rubric checks, each up to 240 characters.")
            value["rubric"] = "\n".join(criteria)
            changed = [key.replace("_", " ") for key in FIELDS if not old or old[key] != value[key]]
            if not changed:
                raise ValueError("There are no changes to save.")
            changes = ("Edited " if old else "Added ") + ", ".join(changed)
        unit = unit or uuid4().hex
        content[unit] = value
        revision = self.conn.execute("""INSERT INTO academy_class_revisions
            (class_id,parent,author,unit,changes,content) VALUES (?,?,?,?,?,?)""",
            (cid, course["draft"], self.uid, unit, changes, json.dumps(content))).lastrowid
        if not self.conn.execute("UPDATE academy_classes SET draft=? WHERE id=? AND draft IS ?",
                                 (revision, cid, course["draft"])).rowcount:
            raise Changed
        return None
