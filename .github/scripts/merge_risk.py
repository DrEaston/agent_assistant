"""Classify pull request merge risk from its diff.

low: only docs/, tests/ or Markdown files.
high: safety workflows (deploy/undo/automerge), Cloud Storage persistence, OAuth/security
      permissions, approval flow, or money/spending paths.
normal: all ordinary app code (merges automatically once CI passes).
A diff we can't read counts as high.

Usage: gh pr diff <n> | python .github/scripts/merge_risk.py -> {"risk": "...", "reasons": [...]}
"""

import json
import re
import sys

LEVELS = ("low", "normal", "high")

HIGH_PATHS = (
    (re.compile(r"^\.github/workflows/(deploy|undo|automerge)\.yml$"), "safety workflow"),
    (re.compile(r"^cloud_persistence\.py$"), "Cloud Storage persistence"),
    (re.compile(r"^core/security/"), "security permissions"),
    (re.compile(r"^approval_flow\.py$"), "approval flow"),
    (re.compile(r"^core/connector/oauth\.py$"), "OAuth authentication"),
    (re.compile(r"billing|payment|checkout|instacart|(^|[/_.-])orders?([/_.-]|$)", re.I),
     "money or spending"),
)


def _low(path):
    return path.startswith(("docs/", "tests/")) or path.lower().endswith(".md")


def classify(paths, added=None):
    """Return (risk, reasons) for the changed paths."""
    paths = [str(p or "").strip() for p in paths or [] if str(p or "").strip()]
    if not paths:
        return "high", ["no changed files could be read"]
    reasons = []
    level = "low"
    for path in paths:
        if _low(path):
            continue
        hits = [why for pattern, why in HIGH_PATHS if pattern.search(path)]
        if hits:
            level = "high"
            reasons.append(f"{path}: {', '.join(hits)}")
        elif level == "low":
            level = "normal"
    if level == "low":
        reasons = ["only docs, tests or Markdown"]
    elif level == "normal":
        reasons = ["no high-risk files"]
    return level, reasons


def parse_diff(text):
    """Changed paths (in order) and their added lines, from a unified diff."""
    paths, added, current = [], {}, None
    for line in str(text or "").splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            old_path, current = match.groups() if match else (None, None)
            for path in (old_path, current):
                if path and path not in added:
                    paths.append(path)
                    added[path] = []
        elif current and line.startswith("+") and not line.startswith("+++"):
            added[current].append(line[1:])
    return paths, added


def main():
    paths, added = parse_diff(sys.stdin.read())
    risk, reasons = classify(paths, added)
    print(json.dumps({"risk": risk, "reasons": reasons, "files": len(paths)}))


if __name__ == "__main__":
    main()
