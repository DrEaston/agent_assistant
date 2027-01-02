"""Private Academy classes. All authority comes from the signed-in account."""
import json
from contextlib import contextmanager
from uuid import uuid4

from core.invitations import Invitations, normalize_email
from database import Database, get_current_user_id

RIGHTS = ("learn", "edit", "review", "publish")
FIELDS = {"lesson": 3000, "assignment": 1200, "rubric": 1600, "model_answer": 1200}
SCHEMA = """
CREATE TABLE IF NOT EXISTS academy_classes (
    id INTEGER PRIMARY KEY, creator INTEGER NOT NULL, title TEXT NOT NULL,
    draft INTEGER, published INTEGER);
CREATE TABLE IF NOT EXISTS academy_class_revisions (
    id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, parent INTEGER,
    author INTEGER NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    unit TEXT NOT NULL, changes TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS academy_class_history ON academy_class_revisions(class_id,id);
CREATE TABLE IF NOT EXISTS academy_class_reviews (
    id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    reviewer INTEGER NOT NULL, grant_id INTEGER, decision TEXT NOT NULL, reason TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS academy_class_releases (
    revision INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, publisher INTEGER NOT NULL,
    review_id INTEGER NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS academy_class_attempts (
    id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, revision INTEGER NOT NULL,
    unit TEXT NOT NULL, learner INTEGER NOT NULL, answer TEXT NOT NULL,
    submitted TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    assessor TEXT, result TEXT, graded TEXT);
CREATE INDEX IF NOT EXISTS academy_learner_attempts ON academy_class_attempts(learner,class_id,id);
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
        inspecting = set(course["rights"]) & {"publish", "review"}
        if "edit" in course["rights"] or (inspecting and course["draft"] != course["published"]):
            view["draft"] = self.snapshot(cid, course["draft"])
            since = course["published"] or 0
            view["history"] = self.history(cid, 0 if "edit" in course["rights"] else since)
            if course["draft"] != course["published"] and any(view["draft"].values()):
                view["candidate"] = True
                view["can_review"] = "review" in course["rights"] and self.independent(course, self.uid)
                view["decision"] = self.decision(course)
                previous = self.snapshot(cid, since)
                view["before"] = {key: data for key, data in previous.items()
                                  if data and data != view["draft"].get(key)}
        if "learn" in course["rights"] and course["published"]:
            lessons = self.snapshot(cid, course["published"])
            view["lessons"] = {key: {"lesson": data["lesson"], "assignment": data["assignment"]}
                               for key, data in lessons.items() if data}
            view["attempts"] = self.attempts(cid)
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

    def candidate(self, cid, right, revision):
        course = self.access(cid, right)
        if (revision != course["draft"] or revision == course["published"]
                or not any(self.snapshot(cid, revision).values())):
            raise Changed
        return course

    def independent(self, course, reviewer):
        return not self.conn.execute("""SELECT 1 FROM academy_class_revisions
            WHERE class_id=? AND author=? AND id>? AND id<=? LIMIT 1""",
            (course["id"], reviewer, course["published"] or 0, course["draft"])).fetchone()

    def review(self, cid, revision, decision, reason):
        course = self.candidate(cid, "review", revision)
        if not self.independent(course, self.uid):
            raise PermissionError
        if decision not in ("approve", "reject"):
            raise ValueError("Choose approve or request changes.")
        self.conn.execute("""INSERT INTO academy_class_reviews
            (class_id,revision,reviewer,grant_id,decision,reason) VALUES (?,?,?,?,?,?)""",
            (cid, revision, self.uid, course["grant_id"], decision, checked(reason, 1500)))

    def decision(self, course):
        # Never fall back to an older approval after a rejection or revocation.
        row = self.conn.execute("""SELECT r.*, u.display_name FROM academy_class_reviews r
            JOIN users u ON u.id=r.reviewer WHERE r.class_id=? AND r.revision=?
            ORDER BY r.id DESC LIMIT 1""", (course["id"], course["draft"])).fetchone()
        if row and self.independent(course, row["reviewer"]) and self.conn.execute("""
            SELECT 1 FROM academy_class_access WHERE id=? AND actor=? AND grant_id IS ?
            AND (actor=creator OR review=1)""", (course["id"], row["reviewer"], row["grant_id"])).fetchone():
            return row

    def publish(self, cid, revision):
        course = self.candidate(cid, "publish", revision)
        review = self.decision(course)
        if not review or review["decision"] != "approve":
            raise Changed
        if not self.conn.execute("""UPDATE academy_classes SET published=?
                WHERE id=? AND draft=? AND published IS ?""",
                (revision, cid, revision, course["published"])).rowcount:
            raise Changed
        self.conn.execute("""INSERT INTO academy_class_releases
            (revision,class_id,publisher,review_id) VALUES (?,?,?,?)""", (revision, cid, self.uid, review["id"]))

    def submit(self, cid, revision, unit, answer):
        course = self.access(cid, "learn")
        if revision != course["published"]:
            raise Changed
        if not self.snapshot(cid, revision).get(unit):
            raise PermissionError
        self.conn.execute("""INSERT INTO academy_class_attempts(class_id,revision,unit,learner,answer)
            VALUES (?,?,?,?,?)""", (cid, revision, unit, self.uid, checked(answer, 2400)))

    def attempts(self, cid):
        self.access(cid, "learn")
        snapshots = {}
        attempts = []
        for row in self.conn.execute("""SELECT * FROM academy_class_attempts
                WHERE class_id=? AND learner=? ORDER BY id DESC""", (cid, self.uid)):
            rev = row["revision"]
            if rev not in snapshots:
                snapshots[rev] = self.snapshot(cid, rev)
            item = snapshots[rev][row["unit"]]
            attempts.append(dict(row, assignment=item["assignment"],
                                 result=json.loads(row["result"]) if row["result"] else None,
                                 example=item["model_answer"] if row["assessor"] else None))
        return attempts

    def pending(self, cid, attempt):
        self.access(cid, "learn")
        row = self.conn.execute("""SELECT a.* FROM academy_class_attempts a
            JOIN academy_class_releases p ON p.class_id=a.class_id AND p.revision=a.revision
            WHERE a.class_id=? AND a.id=? AND a.learner=? AND a.assessor IS NULL""",
            (cid, attempt, self.uid)).fetchone()
        if not row:
            raise PermissionError
        item = self.snapshot(cid, row["revision"])[row["unit"]]
        return item, row["answer"]

    def record_grade(self, cid, attempt, assessment):
        self.access(cid, "learn")
        assessor, result = assessment
        if not self.conn.execute("""UPDATE academy_class_attempts
                SET assessor=?, result=?, graded=CURRENT_TIMESTAMP
                WHERE class_id=? AND id=? AND learner=? AND assessor IS NULL""",
                (assessor, json.dumps(result), cid, attempt, self.uid)).rowcount:
            raise Changed
