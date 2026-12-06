"""Export a saved clip (step 5 of docs/animation_studio_plan.md): a sprite sheet plus a timing file.

Every picture is lined up on the clip's first frame, so Dieter sits still between frames. The timing file is what a
player needs to draw the clip in the app: where each sprite is on which sheet page, and how long it shows.
Nothing is saved: the sheet is made when it is asked for.
"""

from . import editor, frames as fr

COLUMNS = 4
MAX_UNIQUE = 64


def unique_ids(steps):
    seen = []
    for step in steps:
        if step["id"] not in seen:
            seen.append(step["id"])
    return seen


def _raw(ident, load):
    mix = editor.parse_mix(ident)
    if mix:
        a, b, k, n = mix
        return editor.blend(load(a), load(b), k, n), True
    return load(ident), False


def build(clip, load):
    """(timing dict, [sheet page bytes]) for a saved clip. load(id) gives a Media picture as an RGBA image."""
    ids = unique_ids(clip["steps"])
    if not ids:
        raise ValueError("The clip has no frames.")
    if len(ids) > MAX_UNIQUE:
        raise ValueError(f"Too many different frames to export ({len(ids)}; the limit is {MAX_UNIQUE}).")
    placed, target = {}, None
    for ident in ids:
        image, ready = _raw(ident, load)
        if ready:  # an in-between is made on the canvas already
            placed[ident] = image
            continue
        box = fr.box(image)
        if not box:
            raise ValueError("One of the pictures is empty.")
        scale, dx, dy = fr.first_fit(box) if target is None else fr.fit(box, target)
        placed[ident] = fr.place_one(image, scale, dx, dy)
        if target is None:
            target = fr.box(placed[ident])
    sheet = fr.Sheet(len(ids), COLUMNS)
    for ident in ids:
        sheet.add(placed[ident])
    pages = sheet.webp()
    where = {}
    for n, ident in enumerate(ids):
        at = n % fr.Sheet.PAGE
        where[ident] = {"page": n // fr.Sheet.PAGE, "x": (at % sheet.columns) * fr.CANVAS,
                        "y": (at // sheet.columns) * fr.CANVAS}
    plan = editor.plan([(s["id"], s["ms"]) for s in clip["steps"]], clip["mode"])
    timing = {"name": clip["name"], "mode": plan["mode"], "loops": plan["loops"], "total_ms": plan["total_ms"],
              "frame_size": fr.CANVAS, "pages": len(pages),
              "sequence": [dict(where[s["id"]], ms=s["ms"]) for s in plan["sequence"]]}
    return timing, pages
