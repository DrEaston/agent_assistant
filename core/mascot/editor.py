"""The clip editor (/media/lab/editor): string frames from the frame library into a clip and watch it. Preview only:
nothing is saved (saving is step 3 of docs/animation_studio_plan.md). The order and timing live here so they are
tested; the page asks for the plan and just draws it."""

import re

MODES = ("once", "loop", "pingpong")
MIN_MS, MAX_MS = 20, 5000
ID = re.compile(r"[A-Za-z0-9_-]{1,120}")  # Media ids look like med-1a2b3c4d5e6f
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


# Transitions (step 4 of docs/animation_studio_plan.md): an in-between is a frame made on the fly by cross-fading two
# kept frames. It is never saved as a picture: a clip keeps only its id, which says how to make it again.
MIX = re.compile(r"mix__(?P<a>[A-Za-z0-9-]{1,40})__(?P<b>[A-Za-z0-9-]{1,40})__(?P<k>\d{1,2})__(?P<n>\d{1,2})")
MAX_FADE = 8


def mix_id(a, b, k, n):
    return f"mix__{a}__{b}__{k}__{n}"


def parse_mix(ident):
    """'mix__a__b__2__3' -> (a, b, 2, 3) (the 2nd of 3 in-betweens), or None."""
    m = MIX.fullmatch(str(ident))
    if not m:
        return None
    k, n = int(m["k"]), int(m["n"])
    return (m["a"], m["b"], k, n) if 1 <= n <= MAX_FADE and 1 <= k <= n else None


def in_betweens(a, b, n, ms):
    """Steps for n cross-faded in-betweens from frame a to frame b: [(mix id, ms)]."""
    n = max(0, min(MAX_FADE, int(n)))
    return [(mix_id(a, b, k, n), ms) for k in range(1, n + 1)]


def blend(image_a, image_b, k, n):
    """The k-th of n in-betweens: b lined up on a (same bottom centre and size), mixed k/(n+1) of the way to b."""
    from PIL import Image
    from . import frames as fr
    box_a, box_b = fr.box(image_a), fr.box(image_b)
    if not box_a or not box_b:
        raise ValueError("one of the pictures is empty")
    placed_a = fr.place_one(image_a, *fr.first_fit(box_a))
    placed_b = fr.place_one(image_b, *fr.fit(box_b, fr.box(placed_a)))
    return Image.blend(placed_a, placed_b, k / (n + 1))


def seam_between(image_a, image_b):
    """(score, verdict) for the jump from frame a to frame b once b is lined up on a."""
    from . import frames as fr
    box_a, box_b = fr.box(image_a), fr.box(image_b)
    if not box_a or not box_b:
        return None, "jump"
    placed_a = fr.place_one(image_a, *fr.first_fit(box_a))
    placed_b = fr.place_one(image_b, *fr.fit(box_b, fr.box(placed_a)))
    score = fr.seam(placed_a, placed_b)
    return score, fr.verdict(score)
