"""The clip editor (/media/lab/editor): string frames from the frame library into a clip and watch it. Preview only:
nothing is saved (saving is step 3 of docs/animation_studio_plan.md). The order and timing live here so they are
tested; the page asks for the plan and just draws it."""

import re

MODES = ("once", "loop", "pingpong")
MIN_MS, MAX_MS = 20, 5000
ID = re.compile(r"[A-Za-z0-9_-]{1,40}")  # Media ids look like med-1a2b3c4d5e6f
# Presets name the frame by pose and what it shows; the first frame in the library that fits each slot is used.
PRESETS = {
    "blink": {"title": "Blink", "mode": "once", "ms": 30,
              "slots": [("master",), ("eyes:half",), ("eyes:closed", "eyes:shut"), ("eyes:half",), ("master",)]},
    "talk": {"title": "Talk", "mode": "loop", "ms": 120,
             "slots": [("master", "mouth:closed"), ("mouth:slight", "mouth:small", "mouth:open"), ("mouth:ah",),
                       ("mouth:oo",)]},
}


def parse_steps(text):
    """'med-a:30,med-b:30' -> [('med-a', 30), ('med-b', 30)]. Bad or missing times become 100 ms; times are kept between limits."""
    steps = []
    for part in (text or "").split(","):
        ident, _, ms = part.strip().partition(":")
        ident = ident.strip()
        if not ID.fullmatch(ident):
            continue
        ms = int(ms) if ms.strip().isdigit() else 100
        steps.append((int(ident) if ident.isdigit() else ident, max(MIN_MS, min(MAX_MS, ms))))
    return steps


def sequence(steps, mode="once"):
    """What one play draws: [(frame id, ms)]. Ping-pong goes forward then back without showing the ends twice."""
    steps = list(steps)
    if mode == "pingpong" and len(steps) > 2:
        steps = steps + steps[-2:0:-1]
    return steps


def plan(steps, mode="once"):
    """{'sequence': [{'id', 'ms'}], 'total_ms', 'mode', 'loops'} for a play; unknown modes play once."""
    mode = mode if mode in MODES else "once"
    seq = sequence(steps, mode)
    return {"sequence": [{"id": i, "ms": ms} for i, ms in seq], "total_ms": sum(ms for _, ms in seq),
            "mode": mode, "loops": mode != "once"}


def _matches(frame, wanted):
    if wanted == "master":
        return frame["is_master"]
    part, _, what = wanted.partition(":")
    return frame["part"] == part and frame["what"] == what


def preset(name, library, pose=None):
    """A preset filled from the library: {'title', 'mode', 'steps': [(id, ms)], 'missing': [slot names]}, or None."""
    spec = PRESETS.get(name)
    if not spec:
        return None
    poses = [p for p in library["poses"] if pose in (None, p["pose"])]
    frames = [f for p in poses for items in p["groups"].values() for f in items]
    steps, missing = [], []
    for slot in spec["slots"]:
        found = next((f for w in slot for f in frames if _matches(f, w)), None)
        if found:
            steps.append((found["id"], spec["ms"]))
        else:
            missing.append(slot[0])
    return {"title": spec["title"], "mode": spec["mode"], "steps": steps, "missing": missing}


def frames_of(library):
    """The library as a flat list for the editor's pickers: id, label, file, pose."""
    return [{"id": f["id"], "label": f["label"], "file": f["file"], "pose": p["pose"], "flagged": bool(f["flags"])}
            for p in library["poses"] for items in p["groups"].values() for f in items]
