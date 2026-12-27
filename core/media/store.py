"""The Media store: pictures handed to Dieter, waiting for Curtis's OK until he keeps or discards them.

A picture is "waiting" (an assistant sent it), "kept" (he said yes; assistants and apps can use it) or "discarded"
(the bytes are deleted; the row stays as a record). Waiting pictures he never decides on are discarded after
WAIT_DAYS. Only his signed-in pages call keep() and discard(); the connector has no tool for either.

Bytes never go in SQLite (the whole database is downloaded at every start). They're files in a private folder, copied
to Cloud Storage under their own prefix and fetched back on demand, so a start doesn't download every picture. The
folder is not the public /uploads one: pictures are only served through /media/<id>/file to their owner.
Everything is scoped to the signed-in user (get_current_user_id).
"""

import hashlib
import io
import secrets
import time
from pathlib import Path

from database import get_current_user_id

MAX_BYTES = 25 * 1024 * 1024
MAX_VIDEO_BYTES = 30 * 1024 * 1024  # Cloud Run takes uploads up to 32 MB; an 8-second Firefly clip is ~5-15 MB
MAX_PIXELS = 40_000_000
RECIPE_PHOTO_MAX_BYTES = 12 * 1024 * 1024
RECIPE_PHOTO_MAX_PIXELS = 24_000_000
WAIT_DAYS = 7
FORMATS = {"PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp"), "JPEG": ("jpg", "image/jpeg"),
           "GIF": ("gif", "image/gif"), "MP4": ("mp4", "video/mp4"), "MOV": ("mov", "video/quicktime")}
VIDEOS = ("MP4", "MOV")
WHO = {"you": "you", "chatgpt": "ChatGPT", "claude": "Claude"}
STATUSES = ("waiting", "kept", "discarded")

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_items (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    title TEXT DEFAULT '',
    note TEXT DEFAULT '',
    prompt TEXT DEFAULT '',
    source TEXT DEFAULT '',
    made_by TEXT DEFAULT '',
    file_name TEXT DEFAULT '',
    format TEXT DEFAULT '',
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    has_alpha INTEGER DEFAULT 0,
    bytes INTEGER DEFAULT 0,
    sha256 TEXT DEFAULT '',
    created_at REAL,
    decided_at REAL
);
CREATE INDEX IF NOT EXISTS media_items_user ON media_items (user_id, status);
CREATE TABLE IF NOT EXISTS media_references (
    media_id TEXT NOT NULL REFERENCES media_items(id),
    reference_type TEXT NOT NULL,
    reference_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (media_id, reference_type, reference_id)
);
"""


class Invalid(Exception):
    """Something he or an assistant can fix; the message says what."""


def who(made_by):
    return WHO.get(made_by, made_by or "someone")


def _video_size(data):
    """(width, height) from the first video track header (tkhd) of an MP4/MOV, or (0, 0)."""
    at = data.find(b"tkhd")
    while at != -1:
        size = int.from_bytes(data[at - 4:at], "big")
        end = at - 4 + size
        if 84 <= size <= 200 and end <= len(data):
            width = int.from_bytes(data[end - 8:end - 4], "big") >> 16
            height = int.from_bytes(data[end - 4:end], "big") >> 16
            if width and height:
                return width, height
        at = data.find(b"tkhd", at + 4)
    return 0, 0


def inspect_video(data):
    """An MP4 or MOV video (Firefly's clips), or Invalid. Checked by its header: Dieter only stores and plays it."""
    if len(data) > MAX_VIDEO_BYTES:
        raise Invalid("That video is over 30 MB. Firefly's 8-second clips are well under that; try a shorter one.")
    if data[4:8] != b"ftyp" or b"moov" not in data:
        raise Invalid("That video isn't an MP4 Dieter can read.")
    fmt = "MOV" if data[8:12] == b"qt  " else "MP4"
    width, height = _video_size(data)
    ext, mime = FORMATS[fmt]
    return {"format": fmt, "ext": ext, "mime": mime, "width": width, "height": height, "has_alpha": False}


def inspect(data):
    """What the picture (or video) is, or Invalid. Only PNG, WebP, JPEG and GIF pictures, the pixels checked, not
    just the header; and MP4/MOV videos."""
    from PIL import Image

    if not data:
        raise Invalid("No image came with it.")
    if data[4:8] == b"ftyp":
        return inspect_video(data)
    if len(data) > MAX_BYTES:
        raise Invalid("That image is over 25 MB.")
    try:
        with Image.open(io.BytesIO(data)) as image:
            fmt, width, height = image.format, image.width, image.height
            alpha = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
            if fmt not in FORMATS:
                raise Invalid(f"Dieter keeps PNG, WebP, JPEG or GIF pictures, not {fmt or 'this kind of file'}.")
            if width * height > MAX_PIXELS:
                raise Invalid("That image is too big (over 40 megapixels).")
            image.verify()
    except Invalid:
        raise
    except Exception as exc:
        raise Invalid(f"Those {len(data)} bytes aren't a picture Dieter can read ({exc.__class__.__name__}).")
    ext, mime = FORMATS[fmt]
    return {"format": fmt, "ext": ext, "mime": mime, "width": width, "height": height, "has_alpha": bool(alpha)}


def inspect_recipe_photo(data):
    """Validate the deliberately smaller, still-image-only recipe upload surface."""
    info = inspect(data)
    if info["format"] in VIDEOS or info["format"] == "GIF":
        raise Invalid("Recipe bake photos must be a still JPEG, PNG or WebP image.")
    if len(data) > RECIPE_PHOTO_MAX_BYTES or info["width"] * info["height"] > RECIPE_PHOTO_MAX_PIXELS:
        raise Invalid("That recipe photo is too large (12 MB or 24 megapixels maximum).")
    return info


class Blobs:
    """Picture files: a local folder, plus an optional remote copy (Cloud Storage) with put/get/delete(key[, path])."""

    def __init__(self, folder, remote=None):
        self.folder, self.remote = Path(folder), remote

    def _path(self, key):
        return self.folder / key

    def put(self, key, data):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if self.remote:
            self.remote.put(key, path)

    def get(self, key):
        path = self._path(key)
        if not path.exists() and self.remote:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.remote.get(key, path)
        return path.read_bytes() if path.exists() else None

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)
        if self.remote:
            self.remote.delete(key)


class MediaStore:
    def __init__(self, db, blobs):
        self.db, self.blobs, self._ready = db, blobs, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(media_items)")}
            if "social_approved" not in columns:
                conn.execute("ALTER TABLE media_items ADD COLUMN social_approved INTEGER NOT NULL DEFAULT 0")
            conn.commit()
            self._ready = True
        return conn

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in to Dieter first.")
        return user

    @staticmethod
    def _key(row):
        return f"{row['user_id']}/{row['id']}.{FORMATS.get(row['format'], ('bin',))[0]}"

    def _out(self, row):
        item = dict(row)
        item["has_alpha"] = bool(item["has_alpha"])
        item["who"] = who(item["made_by"])
        item["kind"] = "video" if item["format"] in VIDEOS else "picture"
        item["social_approved"] = bool(item.get("social_approved", 0))
        item["page"] = f"/media/{item['id']}"
        item["file"] = f"/media/{item['id']}/file" if item["status"] != "discarded" else ""
        return item

    # ---------- adding ----------

    def _validated_project_id(self, project_id):
        if project_id is None or project_id == "":
            return None
        try:
            pid = int(project_id)
        except (TypeError, ValueError):
            raise Invalid("project_id must be a project number.") from None
        if pid <= 0 or not self.db.get_project_by_id(pid):
            raise Invalid(f"There's no project {project_id}.")
        return pid

    def add(self, data, title, made_by, note="", prompt="", source="", file_name="", *, status="kept", project_id=None):
        """Save a picture (kept immediately by default; optionally attached to a project)."""
        user = self._user()
        title = " ".join(str(title or "").split())[:120]
        if not title:
            raise Invalid("The picture needs a short title, e.g. \"Dieter, eyes half closed\".")
        if made_by not in WHO:
            raise Invalid("made_by is you, chatgpt or claude.")
        if status not in ("kept", "waiting"):
            raise Invalid("status must be kept or waiting.")
        pid = self._validated_project_id(project_id)
        info = inspect(data)
        digest = hashlib.sha256(data).hexdigest()
        conn = self._conn()
        same = conn.execute("SELECT * FROM media_items WHERE user_id = ? AND sha256 = ? AND status != 'discarded'",
                            [user, digest]).fetchone()
        if same:
            if same["status"] == "waiting" and status == "kept":
                self._set(same, "kept")
                same = self._row(same["id"])
            if pid is not None:
                self.attach_to_project(same["id"], pid)
            out = dict(self._out(same), duplicate=True)
            if pid is not None:
                out["project_id"] = pid
            return out
        now = time.time()
        row = {"id": f"med-{secrets.token_hex(6)}", "user_id": user, "status": status,
               "title": title, "note": str(note or "").strip()[:2000], "prompt": str(prompt or "").strip()[:4000],
               "source": " ".join(str(source or "").split())[:300], "made_by": made_by,
               "file_name": " ".join(str(file_name or "").split())[:200], "format": info["format"],
               "width": info["width"], "height": info["height"], "has_alpha": int(info["has_alpha"]),
               "bytes": len(data), "sha256": digest, "created_at": now,
               "decided_at": now if status == "kept" else None}
        self.blobs.put(self._key(row), data)
        conn.execute(f"INSERT INTO media_items ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
        if pid is not None:
            conn.execute(
                "INSERT OR IGNORE INTO media_references(media_id,reference_type,reference_id,created_at) VALUES(?,?,?,?)",
                [row["id"], "project", str(pid), now],
            )
        self.db._commit()
        out = self._out(row)
        if pid is not None:
            out["project_id"] = pid
        return out

    # ---------- reading ----------

    def items(self, status="kept", limit=200):
        if status not in STATUSES + ("all",):
            raise Invalid("show is kept, waiting or all.")
        self.purge()
        sql, args = "SELECT * FROM media_items WHERE user_id = ?", [self._user()]
        if status == "all":
            sql += " AND status != 'discarded'"
        else:
            sql, args = sql + " AND status = ?", args + [status]
        rows = self._conn().execute(sql + " ORDER BY created_at DESC LIMIT ?", args + [limit]).fetchall()
        return [self._out(r) for r in rows]

    def _row(self, item_id):
        row = self._conn().execute("SELECT * FROM media_items WHERE id = ? AND user_id = ?",
                                   [str(item_id or ""), self._user()]).fetchone()
        if not row:
            raise Invalid(f"There's no picture {item_id}. media_list shows them.")
        return row

    def item(self, item_id):
        return self._out(self._row(item_id))

    def read(self, item_id):
        """(bytes, mime) for a waiting or kept picture."""
        row = self._row(item_id)
        if row["status"] == "discarded":
            raise Invalid("That picture was discarded.")
        data = self.blobs.get(self._key(row))
        if data is None:
            raise Invalid("Dieter has the record of that picture but can't find the file.")
        return data, FORMATS.get(row["format"], ("", "application/octet-stream"))[1]

    def kept_picture(self, item_id, user_id=None):
        """Return a kept still owned by user_id, without exposing its blob key."""
        user_id = self._user() if user_id is None else user_id
        row = self._conn().execute(
            "SELECT * FROM media_items WHERE id=? AND user_id=? AND status='kept'",
            [str(item_id or ""), user_id],
        ).fetchone()
        if not row or row["format"] in VIDEOS:
            raise Invalid("Only one of your kept pictures can be used here.")
        return self._out(row)

    def retain(self, item_id, reference_type, reference_id, user_id=None):
        """Idempotently retain a kept owned picture for an app-defined relationship."""
        item = self.kept_picture(item_id, user_id)
        kind = " ".join(str(reference_type or "").split())[:60]
        ref = " ".join(str(reference_id or "").split())[:120]
        if not kind or not ref:
            raise Invalid("A media reference needs a type and identifier.")
        cursor = self._conn().execute(
            "INSERT OR IGNORE INTO media_references(media_id,reference_type,reference_id,created_at) VALUES(?,?,?,?)",
            [item["id"], kind, ref, time.time()],
        )
        self.db._commit()
        return bool(cursor.rowcount)

    def release(self, item_id, reference_type, reference_id):
        cursor = self._conn().execute(
            "DELETE FROM media_references WHERE media_id=? AND reference_type=? AND reference_id=?",
            [str(item_id or ""), str(reference_type or ""), str(reference_id or "")],
        )
        self.db._commit()
        return bool(cursor.rowcount)

    def attach_to_project(self, item_id, project_id):
        """Attach an owned non-discarded media item to a project (promoting waiting to kept)."""
        pid = self._validated_project_id(project_id)
        if pid is None:
            raise Invalid("Choose a project.")
        row = self._row(item_id)
        if row["status"] == "discarded":
            raise Invalid("That picture was discarded.")
        if row["status"] == "waiting":
            self._set(row, "kept")
        cursor = self._conn().execute(
            "INSERT OR IGNORE INTO media_references(media_id,reference_type,reference_id,created_at) VALUES(?,?,?,?)",
            [row["id"], "project", str(pid), time.time()],
        )
        self.db._commit()
        return bool(cursor.rowcount)

    def detach_from_project(self, item_id, project_id):
        """Remove a media item from a project without deleting the underlying file."""
        return self.release(item_id, "project", str(project_id))

    def for_project(self, project_id, limit=100):
        """All non-discarded media items attached to a project for the signed-in user, newest first."""
        rows = self._conn().execute(
            """SELECT m.* FROM media_items m
               JOIN media_references r ON r.media_id = m.id
               WHERE m.user_id = ? AND m.status != 'discarded'
                 AND r.reference_type = 'project' AND r.reference_id = ?
               ORDER BY m.created_at DESC LIMIT ?""",
            [self._user(), str(project_id), limit],
        ).fetchall()
        return [self._out(r) for r in rows]

    def project_ids(self, item_id):
        """Sorted integer project IDs linked to this media item."""
        rows = self._conn().execute(
            "SELECT reference_id FROM media_references WHERE media_id = ? AND reference_type = 'project'",
            [str(item_id or "")],
        ).fetchall()
        ids = []
        for row in rows:
            try:
                ids.append(int(row["reference_id"]))
            except (TypeError, ValueError):
                continue
        return sorted(set(ids))

    def sanitized(self, item_id):
        """Return re-encoded image bytes with metadata removed; caller supplies authorization."""
        from PIL import Image, ImageOps

        row = self._conn().execute("SELECT * FROM media_items WHERE id=? AND status='kept'", [item_id]).fetchone()
        if not row or row["format"] in VIDEOS:
            raise Invalid("That kept picture is unavailable.")
        data = self.blobs.get(self._key(row))
        if data is None:
            raise Invalid("Dieter has the picture record but can't find the file.")
        output = io.BytesIO()
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA"):
                image.save(output, "PNG", optimize=True)
                return output.getvalue(), "image/png"
            image.convert("RGB").save(output, "JPEG", quality=88, optimize=True)
        return output.getvalue(), "image/jpeg"

    def made_from(self, item_id):
        """Pictures made from this one (their source names it): what came out of a Firefly video."""
        rows = self._conn().execute("SELECT * FROM media_items WHERE user_id = ? AND status != 'discarded' AND id != ? "
                                    "AND source LIKE ? ORDER BY created_at",
                                    [self._user(), item_id, f"%{item_id}%"]).fetchall()
        return [self._out(r) for r in rows]

    def videos(self):
        """Kept videos, each with whether anything has been made from it yet."""
        return [dict(v, taken_in=bool(self.made_from(v["id"]))) for v in self.items("kept") if v["kind"] == "video"]

    def social_items(self):
        """Kept pictures explicitly approved by their owner for Social Studio."""
        rows = self._conn().execute(
            "SELECT * FROM media_items WHERE user_id=? AND status='kept' AND social_approved=1 "
            "AND format NOT IN ('MP4','MOV') ORDER BY created_at DESC", [self._user()]).fetchall()
        return [self._out(row) for row in rows]

    def today(self):
        """For the Today page: pictures waiting for his OK (None when there are none)."""
        waiting = self.items("waiting", limit=50)
        return {"waiting": len(waiting), "first": waiting[0]} if waiting else None

    # ---------- deciding (his pages only) ----------

    def keep(self, item_id):
        row = self._row(item_id)
        if row["status"] != "waiting":
            raise Invalid(f"That picture is already {row['status']}.")
        self._set(row, "kept")

    def discard(self, item_id):
        row = self._row(item_id)
        if row["status"] == "discarded":
            raise Invalid("That picture was already discarded.")
        if self._conn().execute("SELECT 1 FROM media_references WHERE media_id=? LIMIT 1", [row["id"]]).fetchone():
            raise Invalid("That picture is still in use. Remove it from the linked feature first.")
        self._drop(row)

    def set_social_approval(self, item_id, approved):
        row = self._row(item_id)
        if row["status"] != "kept" or row["format"] in VIDEOS:
            raise Invalid("Only a kept picture can be approved for Social Studio.")
        self._conn().execute("UPDATE media_items SET social_approved=? WHERE id=?", [int(bool(approved)), row["id"]])
        self.db._commit()
        return self.item(row["id"])

    def _set(self, row, status):
        self._conn().execute("UPDATE media_items SET status = ?, decided_at = ? WHERE id = ?",
                             [status, time.time(), row["id"]])
        self.db._commit()

    def _drop(self, row):
        try:
            self.blobs.delete(self._key(row))
        except Exception as exc:  # the record still says discarded; a stray file is harmless
            print(f"Warning: couldn't delete media file {row['id']}: {exc!r}")
        self._set(row, "discarded")

    def purge(self):
        """Discard this user's waiting pictures older than WAIT_DAYS."""
        cutoff = time.time() - WAIT_DAYS * 86400
        rows = self._conn().execute("SELECT * FROM media_items WHERE user_id = ? AND status = 'waiting' "
                                    "AND created_at < ?", [self._user(), cutoff]).fetchall()
        for row in rows:
            self._drop(row)
        return len(rows)
