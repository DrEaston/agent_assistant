"""Classify pull request merge risk from its diff.

low: only docs/, tests/ or Markdown files.
high: control-plane scripts and workflows, authorization/security boundaries, build workers,
      weakened test gates, Cloud Storage persistence, approval flow, or money/spending paths.
normal: all ordinary app code (merges automatically once CI passes).
A diff we can't read counts as high.

Usage: gh pr diff <n> | python .github/scripts/merge_risk.py -> {"risk": "...", "reasons": [...]}
"""

import json
import re
import sys

LEVELS = ("low", "normal", "high")

HIGH_PATHS = (
    (re.compile(r"^\.github/scripts/"), "merge control script"),
    (re.compile(r"^\.github/workflows/[^/]+\.ya?ml$"), "GitHub workflow"),
    (re.compile(r"^cloud_persistence\.py$"), "Cloud Storage persistence"),
    (re.compile(r"^core/security/"), "security permissions"),
    (re.compile(r"^approval_flow\.py$"), "approval flow"),
    (re.compile(r"^core/connector/oauth\.py$"), "OAuth authentication"),
    (re.compile(r"^core/connector/(authorization|server)\.py$"), "connector authorization boundary"),
    (re.compile(r"^scripts/[^/]*_build_worker\.py$"), "build worker"),
    (re.compile(
        r"^tests/test_(merge_gate|studio_246_defensive_security|studio_234_security_evaluation_plan)\.py$"
    ), "security or merge-gate test"),
    (re.compile(r"billing|payment|checkout|instacart|(^|[/_.-])orders?([/_.-]|$)", re.I),
     "money or spending"),
)


class DiffLines(dict):
    """Added lines plus risk metadata, while remaining compatible with a plain dict."""

    def __init__(self):
        super().__init__()
        self.deleted_test_paths = set()
        self.net_removed_test_paths = set()


def _low(path):
    return path.startswith(("docs/", "tests/")) or path.lower().endswith(".md")


def classify(paths, added=None):
    """Return (risk, reasons) for the changed paths."""
    paths = [str(p or "").strip() for p in paths or [] if str(p or "").strip()]
    if not paths:
        return "high", ["no changed files could be read"]
    reasons = []
    level = "low"
    deleted_tests = getattr(added, "deleted_test_paths", set())
    removed_tests = getattr(added, "net_removed_test_paths", set())
    for path in paths:
        if path in deleted_tests:
            level = "high"
            reasons.append(f"{path}: deleted test file")
            continue
        if path in removed_tests:
            level = "high"
            reasons.append(f"{path}: net removed test functions")
            continue
        hits = [why for pattern, why in HIGH_PATHS if pattern.search(path)]
        if hits:
            level = "high"
            reasons.append(f"{path}: {', '.join(hits)}")
        elif _low(path):
            continue
        elif level == "low":
            level = "normal"
    if level == "low":
        reasons = ["only docs, tests or Markdown"]
    elif level == "normal":
        reasons = ["no high-risk files"]
    return level, reasons


def parse_diff(text):
    """Changed paths (in order) and their added lines, from a unified diff."""
    paths, added, current = [], DiffLines(), None
    test_declarations = {}
    for line in str(text or "").splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            old_path, current = match.groups() if match else (None, None)
            for path in (old_path, current):
                if path and path not in added:
                    paths.append(path)
                    added[path] = []
            if current:
                test_declarations.setdefault(current, [0, 0])
        elif current and line == "+++ /dev/null":
            if current.startswith("tests/"):
                added.deleted_test_paths.add(current)
        elif current and line.startswith("+") and not line.startswith("+++"):
            added[current].append(line[1:])
            if current.startswith("tests/") and re.match(r"^\s*def test_", line[1:]):
                test_declarations[current][1] += 1
        elif current and line.startswith("-") and not line.startswith("---"):
            if current.startswith("tests/") and re.match(r"^\s*def test_", line[1:]):
                test_declarations[current][0] += 1
    added.net_removed_test_paths = {
        path for path, (removed, inserted) in test_declarations.items() if removed > inserted
    }
    return paths, added


def main():
    paths, added = parse_diff(sys.stdin.read())
    risk, reasons = classify(paths, added)
    print(json.dumps({"risk": risk, "reasons": reasons, "files": len(paths)}))


if __name__ == "__main__":
    main()
