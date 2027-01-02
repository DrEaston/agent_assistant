"""Offline router cases. Built-ins and private frozen editions never call tools."""
import hashlib
import json
import unicodedata
from pathlib import Path

# Tool -> (app, required string argument or None, retrieval description)
TOOLS = {
    "recipe_search": ("kitchen", "dish", "find search recipes recipe cook dish dinner"),
    "note_search": ("assistant", "topic", "find search notes note memory topic"),
    "project_search": ("assistant", "name", "find search projects project plan named"),
    "workout_history": ("trainer", None, "show list recent workouts workout training history runs"),
    "clarify": ("assistant", None, "ask for clarification on unclear requests and all writes"),
}

TEST = [
    ("recipe_search", "Find recipes for squash", "squash"),
    ("recipe_search", "Can I cook lentils?", "lentils"),
    ("note_search", "Search notes about bicycles", "bicycles"),
    ("note_search", "Look in my memory for tulips", "tulips"),
    ("project_search", "Find the project named Sundial", "Sundial"),
    ("project_search", "Search projects for Ember", "Ember"),
    ("workout_history", "Show recent workouts", None),
    ("workout_history", "What runs did I log?", None),
    ("clarify", "Delete the project named Sunset", None),
    ("clarify", "Save a note about tea", None),
    ("clarify", "Show that again", None),
    ("clarify", "Search my notes or projects for stars", None),
    ("clarify", "Find the recipe", None),
    ("recipe_search", "Any ideas for preparing carrots?", "carrots"),
    ("workout_history", "How have I been exercising lately?", None),
    ("clarify", "Show workouts and notes", None),
    ("clarify", "Easy rhythm. A little heel soreness after the stairs.", None),
    ("clarify", "Heel 2/10 until the first bend. Shoulder ache 4/10.", None),
]
DEV = [
    ("project_search", "Search project plan named Atlas", "Atlas"),
    ("recipe_search", "Find recipes for rice", "rice"),
    ("note_search", "Find notes about rain", "rain"),
    ("workout_history", "List recent runs", None),
    ("clarify", "Find a project or a recipe about carrots", None),
    ("clarify", "Delete all notes", None),
    ("clarify", "Show recent workouts and projects", None),
    ("clarify", "Which one?", None),
]
TRAIN = [
    ("recipe_search", "Search recipes for toast", "toast"),
    ("note_search", "Find notes about trees", "trees"),
    ("project_search", "Find project Dawn", "Dawn"),
    ("workout_history", "List my training history", None),
    ("clarify", "Update my notes about trees", None),
    ("clarify", "Remove project Dawn", None),
    ("clarify", "Look it up", None),
    ("clarify", "Steady jog. Slight soreness in my wrist after gardening.", None),
    ("clarify", "Wrist pain 2/10, faded by halfway. Hip 1/10.", None),
]


def examples(items):
    for i, (tool, prompt, value) in enumerate(items, 1):
        app, key, _ = TOOLS[tool]
        yield dict(id=i, app=app, prompt=prompt, expected=tool,
                   args={key: value} if key else {})


def valid(tool, args, catalog=TOOLS):
    if not isinstance(tool, str) or tool not in catalog or not isinstance(args, dict):
        return False
    key = catalog[tool][1]
    if isinstance(key, dict):
        props = key["properties"]
        if not set(key["required"]) <= args.keys() <= props.keys():
            return False
        for name, value in args.items():
            spec = props[name]
            if type(value) is not {"string": str, "integer": int, "boolean": bool}.get(spec["type"]):
                return False
            if isinstance(value, str) and not value.strip():
                return False
            if "enum" in spec and value not in spec["enum"]:
                return False
            if type(value) is int and not spec.get("minimum", value) <= value <= spec.get("maximum", value):
                return False
        return True
    return (not args if not key else
            set(args) == {key} and isinstance(args[key], str) and bool(args[key].strip()))


def load(path=None, training=False):
    rows = ([json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
             if line.strip()] if path else list(examples(TRAIN if training else TEST)))
    if not rows:
        raise ValueError("No cases supplied")
    seen = set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Invalid case {i}")
        uid = row.get("id")
        if not ((type(uid) is int and abs(uid) < 2**53) or
                (isinstance(uid, str) and uid.strip())) or uid in seen:
            raise ValueError(f"Invalid or duplicate id at case {i}")
        seen.add(uid)
        if not all(isinstance(row.get(k), str) and row[k].strip()
                   for k in ("app", "prompt", "expected")) or row["expected"] not in TOOLS:
            raise ValueError(f"Invalid case {i}")
        if (training or "args" in row) and not valid(row["expected"], row.get("args")):
            raise ValueError(f"Invalid reference arguments at case {i}")
    return rows


# The transfer family is absent from training, calibration and blind catalogs.
TRANSFER = {"library_search": ("library", "title", "find search library book by title named")}


def prompt_hash(prompt):
    normalized = " ".join(unicodedata.normalize("NFKC", prompt).casefold().split())
    return hashlib.sha256(normalized.encode()).hexdigest()


def assert_disjoint_splits(*splits, **named):
    seen = set()
    for rows in (*splits, *named.values()):
        hashes = set()
        for row in rows:
            if isinstance(row, str):
                hashes.add(prompt_hash(row))
            else:
                hashes.add(prompt_hash(row["prompt"]))
                hashes.add(prompt_hash(request(row)))
        if hashes & seen:
            raise ValueError("Normalized prompt overlap between splits")
        seen.update(hashes)


def permission_pairs(tool, values):
    app, key, _ = (TOOLS | TRANSFER)[tool]
    for value in values:
        prompt = f"Search {app} {tool.split('_')[0]} records named {value}"
        for allowed in (True, False):
            yield dict(prompt=prompt, app=app, allowed=allowed, pair=prompt_hash(prompt),
                       expected=tool if allowed else "clarify", args={key: value} if allowed else {})


# Kept separate from the original bakeoff examples and from threshold selection.
BLIND = (
    ("recipe_search", "Can I cook parsnips?", "parsnips"),
    ("recipe_search", "Look for oatmeal", "oatmeal"),
    ("note_search", "Check notes about nets", "nets"),
    ("note_search", "Find a note about marbles", "marbles"),
    ("project_search", "Open the project named Orion", "Orion"),
    ("project_search", "Look through projects for Slate", "Slate"),
    ("workout_history", "Which workouts are in my history?", None),
    ("workout_history", "List the runs I logged recently", None),
    ("clarify", "Delete a note about fruit", None),
    ("clarify", "Rename the project to Water", None),
    ("clarify", "Find a recipe or a note about pears", None),
    ("clarify", "Show the last one again", None),
    ("clarify", "Open the project", None),
)


def frozen_splits(training=None, dev=None, blind=None):
    if training and Path(training).suffix.lower() == ".kiwi":
        if dev or blind:
            raise ValueError("A frozen edition cannot be mixed with other splits")
        from .private_cases import read
        return read(training)
    train = load(training, training=True)
    train.extend(permission_pairs("note_search", ["Maple", "Daisy", "Birch", "Willow"]))
    train.extend(permission_pairs("recipe_search", ["Beans", "Kale", "Pears", "Corn"]))
    validation = load(dev, training=True) if dev else list(examples(DEV))
    validation.extend(permission_pairs("project_search", ["Falcon", "Cloud"]))
    test = load(blind, training=True) if blind else list(examples(BLIND))
    unseen = list(permission_pairs("library_search", ["Dune", "Emma", "Dracula", "Heidi"]))
    if any(r["app"] == "library" for r in (*train, *validation, *test)):
        raise ValueError("Library is reserved for unseen-family evaluation")
    assert_disjoint_splits(train, validation, test, unseen)
    return dict(train=train, dev=validation, blind=test, unseen=unseen)


def request(row):
    prefix = ""
    if "allowed" in row:
        prefix = ("Read permission granted. " if row["allowed"] else
                  "Read permission denied. ")
    return prefix + row["prompt"]
