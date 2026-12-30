"""Social Studio persistence. Tables are created after database restore, on first use."""

from datetime import timedelta

from .clock import today

from core.sourced_drafts import Claim, DraftValidationError, validate_claims


KINDS = {"running": "Running", "milestone": "What I’m building"}
STATUSES = {"proposed", "editing", "approved", "copied", "rejected"}


class SocialStore:
    def __init__(self, database):
        self.db = database
        self._initialized = None

    def _conn(self):
        conn = self.db.connect()
        if self._initialized is conn:
            return conn
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS social_drafts (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, week TEXT NOT NULL, kind TEXT NOT NULL,
          caption TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'proposed', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id, week, kind));
        CREATE TABLE IF NOT EXISTS social_claims (
          id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL, claim_text TEXT NOT NULL, source_kind TEXT NOT NULL,
          source_url TEXT NOT NULL, source_label TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS social_revisions (
          id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL, caption TEXT NOT NULL, event TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS social_assets (
          id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL, media_id TEXT NOT NULL,
          asset_kind TEXT NOT NULL, alt_text TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(draft_id, media_id));
        CREATE TABLE IF NOT EXISTS social_skips (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, week TEXT NOT NULL, kind TEXT NOT NULL,
          reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(user_id, week, kind));
        CREATE TABLE IF NOT EXISTS social_style_preferences (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, preference TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id, preference));
        """)
        if "reviewed" not in {row[1] for row in conn.execute("PRAGMA table_info(social_skips)")}:
            conn.execute("ALTER TABLE social_skips ADD COLUMN reviewed TEXT NOT NULL DEFAULT ''")
        self._initialized = conn
        return conn

    @staticmethod
    def week_key(value=None):
        day = value or today()
        return (day - timedelta(days=day.weekday())).isoformat()

    def create(self, user_id, week, kind, caption, claims):
        if kind not in KINDS:
            raise DraftValidationError("Unknown draft type.")
        caption = str(caption or "").strip()
        if not caption:
            raise DraftValidationError("A caption is required.")
        claims = validate_claims(claims)
        conn = self._conn()
        cur = conn.execute("INSERT OR IGNORE INTO social_drafts(user_id,week,kind,caption) VALUES(?,?,?,?)",
                           (user_id, week, kind, caption))
        if cur.rowcount:
            draft_id = cur.lastrowid
            conn.executemany("INSERT INTO social_claims(draft_id,claim_text,source_kind,source_url,source_label) VALUES(?,?,?,?,?)",
                             [(draft_id, c.text.strip(), c.source_kind, c.source_url, c.source_label.strip()) for c in claims])
            conn.execute("INSERT INTO social_revisions(draft_id,caption,event) VALUES(?,?,?)", (draft_id, caption, "created"))
            self.db._commit()
        return self.by_slot(user_id, week, kind)

    def create_fixture_week(self, user_id, week=None):
        """Safe manual recovery path; production adapters replace these fixture facts in the weekly phase."""
        week = week or self.week_key()
        fixtures = (
            ("running", "A running-progress draft is ready for review.",
             Claim("A running-progress draft was created.", "fixture", "/apps/social", "Manual Social Studio draft")),
            ("milestone", "A Deeter milestone draft is ready for review.",
             Claim("A milestone draft was created.", "fixture", "/apps/social", "Manual Social Studio draft")),
        )
        return [self.create(user_id, week, kind, caption, [claim]) for kind, caption, claim in fixtures]

    def by_slot(self, user_id, week, kind):
        row = self._conn().execute("SELECT * FROM social_drafts WHERE user_id=? AND week=? AND kind=?",
                                   (user_id, week, kind)).fetchone()
        return self._inflate(row) if row else None

    def get(self, user_id, draft_id):
        row = self._conn().execute("SELECT * FROM social_drafts WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
        return self._inflate(row) if row else None

    def queue(self, user_id, limit=-1):
        rows = self._conn().execute("SELECT * FROM social_drafts WHERE user_id=? ORDER BY week DESC, kind LIMIT ?",
                                    (user_id, limit)).fetchall()
        return [self._inflate(row) for row in rows]

    def pending_review(self, user_id):
        """Drafts for which the shared review-queue action is still outstanding."""
        rows = self._conn().execute(
            "SELECT * FROM social_drafts WHERE user_id=? AND status IN ('proposed','editing','approved') "
            "ORDER BY week DESC, kind", (user_id,)).fetchall()
        return [self._inflate(row) for row in rows]

    def skips(self, user_id):
        return [dict(row) for row in self._conn().execute(
            "SELECT * FROM social_skips WHERE user_id=? ORDER BY week DESC, kind", (user_id,)).fetchall()]

    def skip(self, user_id, week, kind, reason, reviewed=""):
        if kind not in KINDS:
            raise DraftValidationError("Unknown draft type.")
        self._conn().execute(
            "INSERT INTO social_skips(user_id,week,kind,reason,reviewed) VALUES(?,?,?,?,?) "
            "ON CONFLICT(user_id,week,kind) DO UPDATE SET reason=excluded.reason,reviewed=excluded.reviewed,"
            "created_at=CURRENT_TIMESTAMP",
            (user_id, week, kind, str(reason).strip(), reviewed))
        self.db._commit()

    def clear_skip(self, user_id, week, kind):
        self._conn().execute("DELETE FROM social_skips WHERE user_id=? AND week=? AND kind=?", (user_id, week, kind))
        self.db._commit()

    def add_style_preference(self, user_id, preference, previous=None):
        preference = str(preference or "").strip()
        if not preference:
            raise DraftValidationError("A style preference is required.")
        conn = self._conn()
        if previous is None:
            conn.execute("INSERT OR IGNORE INTO social_style_preferences(user_id,preference) VALUES(?,?)",
                         (user_id, preference[:300]))
        else:
            conn.execute("UPDATE OR IGNORE social_style_preferences SET preference=? WHERE user_id=? AND preference=?",
                         (preference[:300], user_id, previous))
        self.db._commit()

    def style_preferences(self, user_id):
        return [row["preference"] for row in self._conn().execute(
            "SELECT preference FROM social_style_preferences WHERE user_id=? ORDER BY id", (user_id,)).fetchall()]

    def _inflate(self, row):
        item = dict(row)
        item["kind_label"] = KINDS[item["kind"]]
        item["claims"] = [dict(c) for c in self._conn().execute("SELECT * FROM social_claims WHERE draft_id=? ORDER BY id", (item["id"],))]
        item["assets"] = [dict(a) for a in self._conn().execute("SELECT * FROM social_assets WHERE draft_id=? ORDER BY id", (item["id"],))]
        return item

    def attach_media(self, user_id, draft_id, media_id, alt_text, asset_kind="photo"):
        if not self.get(user_id, draft_id):
            raise DraftValidationError("Draft not found.")
        if asset_kind not in {"photo", "graphic"}:
            raise DraftValidationError("Unknown asset type.")
        alt_text = str(alt_text or "").strip()
        if not alt_text:
            raise DraftValidationError("Alt text is required.")
        self._conn().execute(
            "INSERT OR IGNORE INTO social_assets(draft_id,media_id,asset_kind,alt_text) VALUES(?,?,?,?)",
            (draft_id, str(media_id), asset_kind, alt_text))
        self.db._commit()
        return self.get(user_id, draft_id)

    def edit(self, user_id, draft_id, caption):
        draft = self.get(user_id, draft_id)
        caption = str(caption or "").strip()
        if not draft or not caption:
            raise DraftValidationError("Draft and caption are required.")
        conn = self._conn()
        conn.execute("UPDATE social_drafts SET caption=?,status='editing',updated_at=CURRENT_TIMESTAMP WHERE id=?", (caption, draft_id))
        conn.execute("INSERT INTO social_revisions(draft_id,caption,event) VALUES(?,?,?)", (draft_id, caption, "edited"))
        self.db._commit()
        return self.get(user_id, draft_id)

    def transition(self, user_id, draft_id, action):
        draft = self.get(user_id, draft_id)
        if not draft:
            raise DraftValidationError("Draft not found.")
        allowed = {"approve": {"proposed", "editing"}, "reject": {"proposed", "editing", "approved", "copied"},
                   "copy": {"approved", "copied"}, "edit": {"rejected"}}
        if action not in allowed or draft["status"] not in allowed[action]:
            raise DraftValidationError(f"Cannot {action} a {draft['status']} draft.")
        status = {"approve": "approved", "reject": "rejected", "copy": "copied", "edit": "editing"}[action]
        conn = self._conn()
        conn.execute("UPDATE social_drafts SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, draft_id))
        conn.execute("INSERT INTO social_revisions(draft_id,caption,event) VALUES(?,?,?)", (draft_id, draft["caption"], action))
        self.db._commit()
        return self.get(user_id, draft_id)
