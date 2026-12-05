"""The frame library (/media/lab/frames): single frames of Dieter, lined up on the master pose and checked.

ChatGPT makes each frame as an edit of the master pose, named by what it shows: `sit_eyes-half.png`,
`sit_mouth-ah.png`, `wake_03.png` (docs/animation_studio_plan.md). A kept Media picture whose file name (or title)
looks like that is a frame. Nothing is saved: the page is built from Media each time it's asked for.
"""

import re

from . import frames as fr

NAME = re.compile(r"^(?P<pose>[a-z]+)(?:[_\-](?P<rest>.+))?$")
MASTER_WORDS = ("master", "base", "open", "neutral")
PARTS = ("eyes", "mouth", "head")
SIZE_OFF = 0.12      # a frame whose Dieter is this much (fraction) bigger or smaller than the master's is flagged
SHIFT_OFF = 0.06     # paws this far (fraction of the master's width) from the master's paws are flagged
RATIO_OFF = 0.1      # canvas shape differing from the master's by this much is flagged


def parse(name):
    """'sit_eyes-half.png' -> {'pose': 'sit', 'part': 'eyes', 'what': 'half', 'label': 'sit_eyes-half'}, or None."""
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", (name or "").strip()).lower().replace(" ", "-")
    m = NAME.match(stem)
    if not m:
        return None
    rest = m.group("rest") or ""
    part, _, what = rest.partition("-")
    if part not in PARTS:
        part, what = "", rest
    return {"pose": m.group("pose"), "part": part, "what": what, "label": stem}


def _is_master(parsed):
    return not parsed["part"] and (not parsed["what"] or parsed["what"] in MASTER_WORDS)


def _name(item):
    return item.get("file_name") or item.get("title") or ""


def find(store):
    """Kept pictures that are named like frames: [(parsed name, item)], and the ones skipped (not frames)."""
    out = []
    for item in store.items("kept", limit=500):
        if item["kind"] != "picture":
            continue
        parsed = parse(_name(item)) or parse(item.get("title") or "")
        if parsed and (parsed["part"] or _is_master(parsed) or re.fullmatch(r"\d+", parsed["what"] or "")):
            out.append((parsed, item))
    # A master on its own isn't a frame library: "notes.png" counts only if some frame of that pose changes something.
    changed = {p["pose"] for p, _ in out if not _is_master(p)}
    return [(p, i) for p, i in out if p["pose"] in changed]


def check(master_box, master_size, box, size):
    """What's off about one frame next to its pose's master (raw pixels in each own picture). [] when it lines up."""
    if box is None:
        return ["the picture is empty: no Dieter (is the background still showing, or fully transparent?)"]
    flags = []
    mw, mh = master_box[2] - master_box[0], master_box[3] - master_box[1]
    w, h = box[2] - box[0], box[3] - box[1]
    if abs((size[0] / size[1]) / (master_size[0] / master_size[1]) - 1) > RATIO_OFF:
        flags.append(f"canvas is {size[0]}x{size[1]}, the master's is {master_size[0]}x{master_size[1]}")
        return flags  # the numbers below only mean something on the same canvas
    k = master_size[0] / size[0]
    grow = (w * h * k * k) / max(1, mw * mh) - 1
    if abs(grow) > SIZE_OFF * 2:
        flags.append(f"Dieter is {abs(round(grow * 100))}% {'bigger' if grow > 0 else 'smaller'} than in the master")
    dx = ((box[0] + box[2]) / 2 * k - (master_box[0] + master_box[2]) / 2) / max(1, mw)
    dy = (box[3] * k - master_box[3]) / max(1, mh)
    if abs(dx) > SHIFT_OFF or abs(dy) > SHIFT_OFF:
        flags.append(f"paws are off the master's by {round(dx * 100)}% across, {round(dy * 100)}% down")
    return flags


def build(store):
    """{'poses': [{'pose', 'master', 'groups': {part: [frame]}}], 'count', 'flagged', 'skipped'}.
    A frame: id, label, file, part, what, flags, seam (against the master after lining up), verdict."""
    found = find(store)
    by_pose = {}
    for parsed, item in found:
        by_pose.setdefault(parsed["pose"], []).append((parsed, item))
    poses, flagged = [], 0
    for pose in sorted(by_pose):
        members = sorted(by_pose[pose], key=lambda pi: pi[0]["label"])
        master = next((pi for pi in members if _is_master(pi[0])), members[0])
        master_img = fr.decode(store.read(master[1]["id"])[0])[0][0]
        master_box = fr.box(master_img)
        fit = fr.first_fit(master_box) if master_box else None
        placed_master = fr.place_one(master_img, *fit) if fit else None
        groups = {}
        for parsed, item in members:
            entry = {"id": item["id"], "label": parsed["label"], "file": item["file"], "page": item["page"],
                     "part": parsed["part"] or "other", "what": parsed["what"] or "master",
                     "is_master": item["id"] == master[1]["id"], "flags": [], "seam": None, "verdict": "ok",
                     "report": "/apps/issues/new?area=Media&page=" + "/media/lab/frames%3Fframe%3D" + parsed["label"]}
            try:
                image = fr.decode(store.read(item["id"])[0])[0][0]
                box = fr.box(image)
                if not entry["is_master"] and master_box:
                    entry["flags"] = check(master_box, master_img.size, box, image.size)
                    if box and placed_master:
                        aligned = fr.place_one(image, *fr.fit(box, fr.box(placed_master)))
                        entry["seam"] = fr.seam(placed_master, aligned)
                        entry["verdict"] = fr.verdict(entry["seam"])
                        if entry["verdict"] == "jump":
                            entry["flags"].append(f"differs a lot from the master even after lining up ({entry['seam']}): "
                                                  "more than the one thing it should change?")
            except Exception as exc:
                entry["flags"].append(str(exc) or "couldn't read the picture")
            flagged += bool(entry["flags"])
            groups.setdefault(entry["part"], []).append(entry)
        ordered = {p: groups[p] for p in (*PARTS, "other") if p in groups}
        poses.append({"pose": pose, "master": master[1]["id"], "groups": ordered})
    return {"poses": poses, "count": len(found), "flagged": flagged, "limits": {"ok": fr.OK, "look": fr.LOOK}}
