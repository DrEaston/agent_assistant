"""Invented examples. No connection to a running app."""
import json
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
]


def examples(items):
    for i, (tool, prompt, value) in enumerate(items, 1):
        app, key, _ = TOOLS[tool]
        yield dict(id=i, app=app, prompt=prompt, expected=tool,
                   args={key: value} if key else {})


def valid(tool, args):
    if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
        return False
    key = TOOLS[tool][1]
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
