"""Build claims: which files a build expects to change, so two builds never edit the same ones at once
(docs/build_collision_plan.md, phase 1).

A claim is a repository-relative POSIX path: a file, a directory (ends with "/"), or a named shared resource
(RESOURCES). Two claims overlap when they are the same file, one contains the other, or a resource's files do.
Tables are made on first use by ClaimStore; they are additive.
"""

from __future__ import annotations

import posixpath
import re
import time

# Shared behaviour that spans several files. Each name maps to the files or directories it covers.
RESOURCES = {
    "navigation": ("templates/base.html", "core/shell/", "apps/assistant/nav.py", "apps/kitchen/nav.py",
                   "apps/trainer/nav.py", "apps/kitchen/thanksgiving/nav.py"),
    "notifications": ("core/notify/",),
    "build-scheduler": ("core/chat/builds.py", "core/chat/claims.py", "core/chat/routes.py",
                        ".github/scripts/dieter_chat.py", "scripts/codex_build_worker.py"),
    "service-worker": ("core/notify/routes.py", "api.py"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_build_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    build_id INTEGER NOT NULL,
    claim TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT DEFAULT 'active',
    source TEXT DEFAULT '',
    created_at REAL,
    released_at REAL,
    UNIQUE (build_id, claim)
);
CREATE INDEX IF NOT EXISTS dieter_build_claims_build ON dieter_build_claims (build_id, state);
CREATE TABLE IF NOT EXISTS dieter_build_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    build_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT DEFAULT '',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_build_events_build ON dieter_build_events (build_id, id);
"""

EVENT_KINDS = {"claim", "wait", "widen", "refresh", "conflict", "release", "merge"}
_RESOURCE_NAME = re.compile(r"^[a-z][a-z-]{1,40}$")
MAX_CLAIMS = 60


def normalize(claim):
    """(claim, kind) for one claim, or ValueError. Rejects empty, absolute, traversal, backslash and .git paths."""
    text = str(claim or "").strip()
    if not text:
        raise ValueError("empty claim")
    if text in RESOURCES:
        return text, "resource"
    if "\\" in text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ValueError(f"not a repository-relative path: {text}")
    is_dir = text.endswith("/")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or ".." in parts or any("\x00" in p for p in parts):
        raise ValueError(f"bad path: {text}")
    if parts[0] == ".git":
        raise ValueError("repository metadata can't be claimed")
    if _RESOURCE_NAME.match(text) and "/" not in text and "." not in text:
        raise ValueError(f"unknown resource: {text}")
    path = posixpath.join(*parts)
    return (path + "/", "directory") if is_dir else (path, "file")


def normalize_all(claims):
    """Sorted, de-duplicated [(claim, kind)] from a list of claims; ValueError if any is bad or there are too many."""
    if isinstance(claims, str) or not isinstance(claims, (list, tuple, set)):
        raise ValueError("claims must be a list")
    result = {normalize(c) for c in claims}
    if not result:
        raise ValueError("no claims")
    if len(result) > MAX_CLAIMS:
        raise ValueError("too many claims; claim directories instead")
    return sorted(result)


def _expand(claim, kind):
    if kind == "resource":
        return [(p, "directory" if p.endswith("/") else "file") for p in RESOURCES[claim]]
    return [(claim, kind)]


def _paths_overlap(a, b):
    """Two normalized paths (directories end with "/") are the same, or one contains the other."""
    if a == b:
        return True
    if a.endswith("/") and b.startswith(a):
        return True
    return b.endswith("/") and a.startswith(b)


def overlap(a, b):
    """Whether two (claim, kind) pairs overlap. Symmetric."""
    return any(_paths_overlap(x, y) for x, _ in _expand(*a) for y, _ in _expand(*b))


def area_claims(area):
    """A conservative fallback claim for a Studio Area: the directories its pipeline owns (nothing when unknown)."""
    try:
        from apps.pipeline import pipeline_for_area
    except Exception:
        return []
    pipeline = pipeline_for_area(area) if str(area or "").strip() else None
    found = []
    for path in (pipeline.owned_paths if pipeline else ()):
        if path.endswith("/"):
            try:
                found.append(normalize(path))
            except ValueError:
                pass
    return sorted(set(found))


def summary(claims):
    """Short words for Now: "navigation + 2 files" (resources by name, then paths counted). No private text."""
    claims = list(claims)
    resources = sorted(c for c, k in claims if k == "resource")
    others = [c for c, k in claims if k != "resource"]
    parts = list(resources)
    if others:
        parts.append(others[0] if len(others) == 1 and not resources else
                     f"{len(others)} file{'s' if len(others) != 1 else ''} or folders")
    return " + ".join(parts) or "nothing yet"


class ClaimStore:
    """Claims and events. `conn` is a callable returning the database connection; `commit` saves (db._commit)."""

    def __init__(self, conn, commit):
        self._get, self._commit, self._ready = conn, commit, False

    def _conn(self):
        conn = self._get()
        if not self._ready:
            conn.executescript(SCHEMA)
            self._commit()
            self._ready = True
        return conn

    def event(self, build_id, kind, detail=""):
        if kind not in EVENT_KINDS:
            raise ValueError(f"unknown event kind: {kind}")
        self._conn().execute("INSERT INTO dieter_build_events (build_id, kind, detail, created_at) VALUES (?, ?, ?, ?)",
                             (int(build_id), kind, str(detail or "")[:300], time.time()))
        self._commit()

    def events(self, build_id):
        rows = self._conn().execute("SELECT kind, detail, created_at FROM dieter_build_events WHERE build_id = ? "
                                    "ORDER BY id", (int(build_id),)).fetchall()
        return [dict(r) for r in rows]

    def claims(self, build_id, active_only=True):
        sql = "SELECT claim, kind FROM dieter_build_claims WHERE build_id = ?" + (" AND state = 'active'" if active_only else "")
        return [(r["claim"], r["kind"]) for r in self._conn().execute(sql + " ORDER BY claim", (int(build_id),))]

    def add(self, build_id, claims, source="agent"):
        """Record claims for a build. They only widen: existing claims stay. Returns the list of new ones."""
        wanted = normalize_all(claims)
        have = set(self.claims(build_id, active_only=False))
        fresh = [c for c in wanted if c not in have]
        now = time.time()
        for claim, kind in fresh:
            self._conn().execute("INSERT INTO dieter_build_claims (build_id, claim, kind, state, source, created_at) "
                                 "VALUES (?, ?, ?, 'active', ?, ?)", (int(build_id), claim, kind, str(source)[:20], now))
        self._commit()
        if fresh:
            self.event(build_id, "widen" if have else "claim", ", ".join(c for c, _ in fresh)[:280])
        return fresh

    def release(self, build_id):
        cur = self._conn().execute("UPDATE dieter_build_claims SET state = 'released', released_at = ? "
                                   "WHERE build_id = ? AND state = 'active'", (time.time(), int(build_id)))
        self._commit()
        if cur.rowcount:
            self.event(build_id, "release", f"{cur.rowcount} claims")

    def holders(self, build_ids):
        """{build_id: [(claim, kind)]} of active claims for these builds."""
        found = {}
        for build_id in build_ids:
            claims = self.claims(build_id)
            if claims:
                found[int(build_id)] = claims
        return found

    def conflicts(self, claims, holders):
        """Who holds something overlapping `claims`: [(build_id, claim)] among {build_id: claims} holders."""
        mine = list(claims)
        return [(build_id, theirs[0]) for build_id, held in sorted(holders.items()) for theirs in held
                if any(overlap(m, theirs) for m in mine)][:10]
