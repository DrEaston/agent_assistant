"""How risky a pull request is, from the files it changes (Studio #224, docs/merge_risk_plan.md).

low: only docs/, tests/ or Markdown files. high: the build and routing system, the merge and deploy scripts and
workflows, saved data (database.py, any store.py, or a diff that adds CREATE/ALTER/DROP TABLE), or anything about
money and spending. normal: everything else. A diff we can't read counts as high.

Usage: gh pr diff <n> | python .github/scripts/merge_risk.py   ->  {"risk": "...", "reasons": [...]}
"""

import json
import re
import sys

LEVELS = ("low", "normal", "high")

HIGH_PATHS = (
    (re.compile(r"^cloud_persistence\.py$"), "Cloud Storage persistence"),
    (re.compile(r"^core/security/"), "security permissions"),
    (re.compile(r"^approval_flow\.py$"), "approval flow"),
    (re.compile(r"^core/chat/"), "build and routing system (core/chat/)"),
    (re.compile(r"^core/connector/"), "connector authentication and authorization"),
    (re.compile(r"^core/coordination/pr_review(?:s|_connector)\.py$"), "independent review gate"),
    (re.compile(r"^scripts/codex_build_worker\.py$"), "Codex build worker"),
    (re.compile(r"^api\.py$"), "authentication and shared routing (api.py)"),
    (re.compile(r"^apps/pipeline\.py$"), "app ownership list (apps/pipeline.py)"),
    (re.compile(r"^\.github/scripts/"), "merge and build scripts (.github/scripts/)"),
    (re.compile(r"^\.github/workflows/"), "GitHub workflows"),
    (re.compile(r"^database\.py$"), "the shared data layer (database.py)"),
    (re.compile(r"(^|/)store\.py$"), "saved data (a store.py)"),
    (re.compile(r"usage|credit|spend|billing|payment|checkout|instacart|(^|[/_.-])orders?([/_.-]|$)", re.I),
     "money or spending"),
)
SCHEMA = re.compile(r"\b(CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|DROP\s+INDEX)\b", re.I)


def _low(path):
    return path.startswith(("docs/", "tests/")) or path.lower().endswith(".md")


def classify(paths, added=None):
    """(risk, reasons) for the changed paths. added maps a path to its added lines (for the schema check)."""
    paths = [str(p or "").strip() for p in paths or [] if str(p or "").strip()]
    added = added or {}
    if not paths:
        return "high", ["no changed files could be read"]
    reasons = []
    level = "low"
    for path in paths:
        if _low(path):
            continue
        hits = [why for pattern, why in HIGH_PATHS if pattern.search(path)]
        if any(SCHEMA.search(line) for line in added.get(path, [])):
            hits.append("database schema change")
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
