"""Saved layouts for pages Curtis edits in Visual Edit Mode (core/ui/static/visual_editor.js).

A layout is structured data, never HTML: block order, hidden blocks, free-canvas offsets and sizes, text overrides
(plain text only), custom blocks from a fixed list of kinds, and colour/gradient styles from a whitelist (hex or a
named Deeter colour). `clean()` rebuilds the layout from only what it understands, so nothing else is ever stored
or served. Only a signed-in admin can save, reset or read the editing copy; the page itself reads the saved layout
with `get()` and applies it for everyone, which is why it has to be clean.

The table is made on first use, and saved with db._commit() so the backup to Cloud Storage starts.
"""

import json
import re
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

PAGE_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
BLOCK_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
CUSTOM_ID = re.compile(r"^custom-[a-z0-9]{3,12}$")
HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
COLOR_TOKENS = ("trainer", "kitchen", "studio", "deeter", "neutral", "accent", "border", "surface")
MODES = ("flow", "free")
CUSTOM_KINDS = ("card", "header", "callout", "split", "note")
GRADIENT_STYLES = ("sheen", "glow", "linear")
COLOR_FIELDS = ("accent_color", "title_color", "border_color", "gradient_from", "gradient_to")
PAGE_STYLE = "_page"
MAX_BYTES = 100_000
MAX_BLOCKS = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_layouts (
    page_key TEXT PRIMARY KEY,
    layout_json TEXT NOT NULL,
    updated_at REAL
)
"""


class LayoutError(ValueError):
    """The layout holds something we don't accept."""


def _text(value, limit):
    if not isinstance(value, str):
        raise LayoutError("Text must be a string.")
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
    value = value.replace("<", "").replace(">", "")  # plain text only; the page also shows it with textContent
    return value.strip()[:limit]


def _block_id(value, pattern=BLOCK_ID):
    if not isinstance(value, str) or not pattern.match(value):
        raise LayoutError(f"Not a block id: {str(value)[:40]!r}")
    return value


def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LayoutError("Expected a number.")
    return int(max(low, min(high, round(value))))


def _color(value):
    value = value.lower() if isinstance(value, str) else value
    if not isinstance(value, str) or not (HEX.match(value) or value in COLOR_TOKENS):
        raise LayoutError("Colours are a hex code or a Deeter colour name.")
    return value


def _style(raw):
    if not isinstance(raw, dict):
        raise LayoutError("A style must be an object.")
    out = {}
    for field in COLOR_FIELDS:
        if raw.get(field) not in (None, ""):
            out[field] = _color(raw[field])
    if "gradient_enabled" in raw:
        out["gradient_enabled"] = bool(raw["gradient_enabled"])
    if raw.get("gradient_style") not in (None, ""):
        if raw["gradient_style"] not in GRADIENT_STYLES:
            raise LayoutError("Unknown gradient style.")
        out["gradient_style"] = raw["gradient_style"]
    if raw.get("gradient_angle") is not None:
        out["gradient_angle"] = _number(raw["gradient_angle"], 0, 360)
    if raw.get("gradient_alpha") is not None:
        out["gradient_alpha"] = _number(raw["gradient_alpha"], 0, 30)
    return out


def clean(raw):
    """Return the layout rebuilt from what we accept, or raise LayoutError."""
    if not isinstance(raw, dict):
        raise LayoutError("A layout must be an object.")
    out = {"mode": "flow", "order": [], "hidden": [], "free": {}, "z": {}, "texts": {}, "custom": [], "styles": {}}
    if raw.get("mode", "flow") not in MODES:
        raise LayoutError("Unknown layout mode.")
    out["mode"] = raw.get("mode", "flow")
    for key in ("order", "hidden"):
        items = raw.get(key, [])
        if not isinstance(items, list) or len(items) > MAX_BLOCKS:
            raise LayoutError(f"{key} must be a short list.")
        seen = []
        for item in items:
            item = _block_id(item)
            if item not in seen:
                seen.append(item)
        out[key] = seen
    free = raw.get("free", {})
    if not isinstance(free, dict) or len(free) > MAX_BLOCKS:
        raise LayoutError("free must be an object.")
    for block, box in free.items():
        if not isinstance(box, dict):
            raise LayoutError("A free-canvas box must be an object.")
        item = {"x": _number(box.get("x", 0), -3000, 5000), "y": _number(box.get("y", 0), -3000, 5000)}
        for size in ("w", "h"):
            if box.get(size) is not None:
                item[size] = _number(box[size], 40, 4000)
        out["free"][_block_id(block)] = item
    z = raw.get("z", {})
    if not isinstance(z, dict) or len(z) > MAX_BLOCKS:
        raise LayoutError("z must be an object.")
    for block, level in z.items():
        out["z"][_block_id(block)] = _number(level, -5, 50)
    texts = raw.get("texts", {})
    if not isinstance(texts, dict) or len(texts) > MAX_BLOCKS:
        raise LayoutError("texts must be an object.")
    for block, edits in texts.items():
        if not isinstance(edits, dict) or len(edits) > 40:
            raise LayoutError("A block's text edits must be a short object.")
        cleaned = {}
        for index, value in edits.items():
            if not isinstance(index, str) or not index.isdigit() or len(index) > 3:
                raise LayoutError("Text edits are keyed by position.")
            cleaned[str(int(index))] = _text(value, 2000)
        out["texts"][_block_id(block)] = cleaned
    custom = raw.get("custom", [])
    if not isinstance(custom, list) or len(custom) > 40:
        raise LayoutError("custom must be a short list.")
    for block in custom:
        if not isinstance(block, dict) or block.get("kind") not in CUSTOM_KINDS:
            raise LayoutError("Unknown custom block kind.")
        out["custom"].append({"id": _block_id(block.get("id"), CUSTOM_ID), "kind": block["kind"],
                              "title": _text(block.get("title", ""), 200), "body": _text(block.get("body", ""), 2000)})
    styles = raw.get("styles", {})
    if not isinstance(styles, dict) or len(styles) > MAX_BLOCKS + 1:
        raise LayoutError("styles must be an object.")
    for block, style in styles.items():
        key = block if block == PAGE_STYLE else _block_id(block)
        out["styles"][key] = _style(style)
    if len(json.dumps(out)) > MAX_BYTES:
        raise LayoutError("That layout is too big.")
    return out


class Store:
    def __init__(self, db):
        self.db = db
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.execute(SCHEMA)
            conn.commit()
            self._ready = True
        return conn

    def get(self, page_key):
        row = self._conn().execute("SELECT layout_json FROM page_layouts WHERE page_key = ?", (page_key,)).fetchone()
        if not row:
            return None
        try:
            return clean(json.loads(row["layout_json"]))
        except (ValueError, TypeError):
            return None  # never serve something that doesn't pass the checks

    def save(self, page_key, layout):
        layout = clean(layout)
        self._conn().execute(
            "INSERT INTO page_layouts (page_key, layout_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(page_key) DO UPDATE SET layout_json = excluded.layout_json, updated_at = excluded.updated_at",
            (page_key, json.dumps(layout), time.time()))
        self.db._commit()
        return layout

    def delete(self, page_key):
        cur = self._conn().execute("DELETE FROM page_layouts WHERE page_key = ?", (page_key,))
        self.db._commit()
        return cur.rowcount > 0


_state = {"store": None, "is_admin": lambda request: False}
router = APIRouter(prefix="/api/admin/page-layouts")


def configure(db, is_admin):
    _state["store"] = Store(db)
    _state["is_admin"] = is_admin


def get(page_key):
    """The saved, checked layout for a page (what the page applies for everyone), or None."""
    store = _state["store"]
    if store is None:
        return None
    try:
        return store.get(page_key)
    except Exception:  # a layout problem must never take the page down
        return None


def _admin_store(request, page_key):
    if not _state["is_admin"](request):
        raise HTTPException(status_code=403, detail="Admin access required.")
    if not PAGE_KEY.match(page_key) or _state["store"] is None:
        raise HTTPException(status_code=404, detail="No such page.")
    return _state["store"]


@router.get("/{page_key}")
def read(request: Request, page_key: str):
    return JSONResponse({"page_key": page_key, "layout": _admin_store(request, page_key).get(page_key)})


@router.post("/{page_key}")
async def save(request: Request, page_key: str):
    store = _admin_store(request, page_key)
    if (request.headers.get("content-length") or "0").isdigit() and int(request.headers["content-length"]) > MAX_BYTES * 2:
        raise HTTPException(status_code=413, detail="That layout is too big.")
    try:
        body = await request.json()
        layout = store.save(page_key, body.get("layout") if isinstance(body, dict) else None)
    except (LayoutError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return JSONResponse({"page_key": page_key, "layout": layout})


@router.delete("/{page_key}")
def reset(request: Request, page_key: str):
    deleted = _admin_store(request, page_key).delete(page_key)
    return JSONResponse({"page_key": page_key, "reset": True, "had_layout": deleted})
