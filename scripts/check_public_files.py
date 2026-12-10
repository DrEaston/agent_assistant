"""Stop private research results and personal data from entering this public repository (Studio #150).

    python scripts/check_public_files.py --staged     before a commit: what's about to be committed
    python scripts/check_public_files.py              every tracked file (the tests run this too)
    python scripts/check_public_files.py --install    run the --staged check before every commit in this clone

Anything pushed here is public at once, on any branch, and stays in old commits after it's deleted. So the check
before a commit is the one that protects; the test is the backstop. It prints file names and reasons, never
contents. See docs/public_repo_check.md.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]

# Reviewed one at a time. Add a file only when its contents are fine for anyone to read, and say why.
REVIEWED = {
    "docs/examples/ragnar_trail_arizona_2026_legs.csv": "a race plan kept as an example",
    "docs/examples/ragnar_trail_arizona_2026_loops.csv": "course distances and climbs only",
    "docs/capstone_writeup.md": "internal draft with its results removed; whether it stays is Curtis's call on #150",
}

# Generators put this in every file they write, so a result is caught under any name. Split so this file isn't a match.
MARKER = "PRIVATE-RESEARCH-" + "RESULT"

DATA_TYPES = {
    ".db", ".sqlite", ".sqlite3", ".csv", ".tsv", ".jsonl", ".ndjson", ".parquet", ".feather", ".arrow", ".xlsx", ".xls",
    ".npy", ".npz", ".pkl", ".pickle", ".joblib", ".h5", ".hdf5", ".mat", ".ipynb", ".fit", ".gpx", ".tcx",
    ".tif", ".tiff", ".nd2", ".czi", ".pt", ".pth", ".ckpt", ".onnx", ".safetensors", ".gguf", ".zip", ".gz", ".7z", ".tar",
}
SIGNATURES = (b"SQLite format 3\x00", b"\x89HDF\r\n", b"\x93NUMPY", b"PAR1", b"PK\x03\x04", b"\x1f\x8b")
RESULT_FOLDER = re.compile(r"^(data|runs|(.+[_-])?(results?|outputs?|inventory))$", re.I)
CODE_TYPES = {".py", ".html", ".css", ".js"}
RESULT_KEYS = re.compile(r"^(h[0-9]+(_.+)?|recall|precision|p_value|effect_size|leg_load.*|.*_per_min|suffer_score|"
                         r"heartrate|velocity_smooth|latlng|polyline|summary_polyline)$", re.I)
# "recall was 0.12" is a finding; "recall at least 0.85" is a target, and doesn't match.
FINDING = re.compile(r"\b(recall|precision|effect size|p[- ]value|confidence interval|relative effort per minute)\b"
                     r"\**\s*(=|:|of|was|is|came out at)\s*\**-?\d*\.\d+", re.I)
INTERNAL = re.compile(r"\bdo not publish this\b|\binternal (write-up )?draft\b|\bnot for publication\b", re.I)


def _has_result_numbers(value):
    if isinstance(value, dict):
        return any((RESULT_KEYS.match(str(k)) and _has_number(v)) or _has_result_numbers(v) for k, v in value.items())
    return isinstance(value, list) and any(_has_result_numbers(v) for v in value)


def _has_number(value):
    if isinstance(value, dict):
        return any(_has_number(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_number(v) for v in value)
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def reason(path, content):
    """Why this file shouldn't be in a public repository, or None. path uses forward slashes; content is bytes."""
    if MARKER.encode() in content:     # never excused by REVIEWED
        return "it's marked as a generated private result"
    if path in REVIEWED:
        return None
    p = PurePosixPath(path)
    kind = p.suffix.lower()
    if kind in DATA_TYPES or content.startswith(SIGNATURES):
        return "it's a data file"
    if kind not in CODE_TYPES and any(RESULT_FOLDER.match(part) for part in p.parts[:-1]):
        return "it's in a results or data folder"
    if kind == ".svg" and "static" not in p.parts:
        return "it's a chart or drawing outside an app's static folder"
    text = content.decode("utf-8", "replace")
    if kind == ".json":
        try:
            if _has_result_numbers(json.loads(text)):
                return "it holds research results or activity data"
        except ValueError:
            pass
    if kind in (".md", ".txt"):
        if INTERNAL.search(text):
            return "it says it's an internal draft"
        if FINDING.search(text):
            return "it states a measured research result"
    return None


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def check(root=ROOT, staged=False):
    """[(path, reason)] for the tracked files, or only for what's staged. Reads what git holds, not the working copy."""
    listing = ("diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z") if staged else ("ls-files", "-z")
    paths = sorted({p for p in _git(root, *listing).decode("utf-8", "surrogateescape").split("\0") if p})
    found = []
    for path in paths:
        try:
            content = _git(root, "show", f":{path}")
        except subprocess.CalledProcessError:      # a submodule or an unmerged file has no single staged copy
            found.append((path, "git can't show its staged copy"))
            continue
        why = reason(path, content)
        if why:
            found.append((path, why))
    return found


HOOK = """
# >>> dieter public files check (scripts/check_public_files.py)
top=$(git rev-parse --show-toplevel)
if [ -f "$top/scripts/check_public_files.py" ]; then
  py=python3; "$py" -c "" 2>/dev/null || py=python     # on Windows python3 can be a stub that only opens the Store
  "$py" "$top/scripts/check_public_files.py" --staged --root "$top" || exit 1
fi
# <<< dieter public files check
"""


def install(root=ROOT):
    """Adds the check at the top of this clone's pre-commit hook, keeping whatever the hook already does."""
    folder = Path(_git(root, "rev-parse", "--git-path", "hooks").decode().strip())
    folder = folder if folder.is_absolute() else Path(root) / folder
    folder.mkdir(parents=True, exist_ok=True)
    hook = folder / "pre-commit"
    old = hook.read_text(encoding="utf-8") if hook.exists() else "#!/bin/sh\n"
    if ">>> dieter public files check" in old:
        return hook
    first, _, rest = old.partition("\n")
    if not (first.startswith("#!") and first.rstrip().endswith("sh")):
        raise SystemExit(f"{hook} isn't a shell script; add the --staged check to it by hand.")
    hook.write_text(first + "\n" + HOOK + rest, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--staged", action="store_true", help="only what's about to be committed")
    parser.add_argument("--install", action="store_true", help="run --staged before every commit in this clone")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    if args.install:
        print(f"Installed in {install(args.root)}")
        return 0
    found = check(args.root, staged=args.staged)
    for path, why in found:
        print(f"{path}: {why}", file=sys.stderr)
    if found:
        print("This repository is public. Keep these out of it (data/ is ignored by git), or see "
              "docs/public_repo_check.md.", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
