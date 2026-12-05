"""Clips built in the clip editor, saved in Dieter's data (docs/animation_studio_plan.md, step 3).

A saved clip is a name, how it plays (once / loop / ping-pong) and its frames with times: Media picture ids, not
copies of pictures. Made on first use; saved with db._commit() so the backup to Cloud Storage starts.
Scoped to the signed-in user.
"""

import json
import re
import secrets
import time

from database import get_current_user_id

from . import editor

MAX_STEPS = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS mascot_clips (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'once',
    steps TEXT NOT NULL DEFAULT '[]',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS mascot_clips_user ON mascot_clips (user_id);
"""


class Invalid(Exception):
    """Something he can fix; the message says what."""


class ClipStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            conn.commit()
            self._ready = True
        return conn

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in to Dieter first.")
        return user

    @staticmethod
    def _out(row):
        steps = [{"id": i, "ms": ms} for i, ms in json.loads(row["steps"])]
        return {"id": row["id"], "name": row["name"], "mode": row["mode"], "steps": steps,
                "total_ms": sum(s["ms"] for s in steps)}

    def list(self):
        rows = self._conn().execute("SELECT * FROM mascot_clips WHERE user_id = ? ORDER BY name COLLATE NOCASE",
                                    (self._user(),)).fetchall()
        return [self._out(r) for r in rows]

    def get(self, clip_id):
        row = self._conn().execute("SELECT * FROM mascot_clips WHERE id = ? AND user_id = ?",
                                   (clip_id, self._user())).fetchone()
        return self._out(row) if row else None

    def save(self, name, mode, steps, clip_id=None):
        """Create a clip, or replace the one called clip_id. Saving a name that's already used replaces that clip."""
        user = self._user()
        name = re.sub(r"\s+", " ", (name or "").strip())[:60]
        if not name:
            raise Invalid("Give the clip a name.")
        steps = list(steps)[:MAX_STEPS]
        if not steps:
            raise Invalid("Add at least one frame first.")
        mode = mode if mode in editor.MODES else "once"
        conn, now = self._conn(), time.time()
        if not clip_id:
            same = conn.execute("SELECT id FROM mascot_clips WHERE user_id = ? AND name = ? COLLATE NOCASE",
                                (user, name)).fetchone()
            clip_id = same["id"] if same else None
        elif not self.get(clip_id):
            raise Invalid("That clip is gone.")
        data = json.dumps([[i, ms] for i, ms in steps])
        if clip_id:
            conn.execute("UPDATE mascot_clips SET name = ?, mode = ?, steps = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                         (name, mode, data, now, clip_id, user))
        else:
            clip_id = f"clip-{secrets.token_hex(5)}"
            conn.execute("INSERT INTO mascot_clips (id, user_id, name, mode, steps, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (clip_id, user, name, mode, data, now, now))
        self.db._commit()
        return self.get(clip_id)

    def delete(self, clip_id):
        self._conn().execute("DELETE FROM mascot_clips WHERE id = ? AND user_id = ?", (clip_id, self._user()))
        self.db._commit()
