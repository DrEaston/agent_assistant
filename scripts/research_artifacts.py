"""Private offline research artifacts shared by the two bakeoffs."""
import hashlib
import json
import math
from pathlib import Path
import re


def outside_git(path):
    path = Path(path).resolve()
    if any((p / ".git").exists() for p in (path, *path.parents)):
        raise ValueError("Choose an output directory outside Git")
    path.mkdir(parents=True, exist_ok=True)
    return path


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def clean_card(card):
    result = {}
    for name, values in card.items():
        row = {k: round(float(v), 6) for k, v in values.items()
               if type(v) in (float, int) and math.isfinite(v)}
        if row:
            if len(row) > 16 or any(not re.fullmatch(r"[A-Za-z0-9_. /-]{1,40}", k)
                                    for k in (name, *row)):
                raise ValueError("Invalid Lab scorecard row")
            result[name] = row
    if not 1 <= len(result) <= 12:
        raise ValueError("Expected one to twelve Lab scorecard sections")
    return result
