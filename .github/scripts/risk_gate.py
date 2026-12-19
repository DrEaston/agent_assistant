"""Lean risk gate for the automerge and risk-label workflows.

    python .github/scripts/risk_gate.py check <pr> <sha>   exit 0 to merge, 1 to hold
    python .github/scripts/risk_gate.py recheck            kept as a no-op for automerge.yml

low and normal PRs merge automatically once CI passes. high PRs (safety workflows, OAuth,
Cloud Storage persistence, security, spending) are labelled `hold` with one comment per
commit for Curtis to review and merge directly — no multi-agent provenance ledger.
"""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_risk  # noqa: E402

LABELS = {"low": "0e8a16", "normal": "fbca04", "high": "d93f0b"}
MARKER = "<!-- dieter-risk-gate:{sha} -->"


def gh(*args, stdin=None):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, input=stdin)
    return result.returncode, result.stdout


def label(pr, risk, current, run=gh):
    for level, colour in LABELS.items():
        run("label", "create", f"risk-{level}", "--color", colour, "--force",
            "--description", f"Merge risk: {level}")
    stale = [f"risk-{level}" for level in LABELS if level != risk and f"risk-{level}" in current]
    args = ["pr", "edit", str(pr), "--add-label", f"risk-{risk}"]
    for name in stale:
        args += ["--remove-label", name]
    if f"risk-{risk}" not in current or stale:
        run(*args)


def comment_once(pr, sha, text, run=gh):
    marker = MARKER.format(sha=sha)
    code, out = run("api", f"repos/{{owner}}/{{repo}}/issues/{pr}/comments?per_page=100", "--jq", ".[].body")
    if code == 0 and marker in out:
        return False
    run("pr", "comment", str(pr), "--body", f"{text}\n\n{marker}")
    return True


def check(pr, sha, run=gh):
    diff_code, diff = run("pr", "diff", str(pr))
    paths, added = merge_risk.parse_diff(diff if diff_code == 0 else "")
    risk, reasons = merge_risk.classify(paths, added)
    code, out = run("pr", "view", str(pr), "--json", "labels", "--jq", "[.labels[].name]")
    current = json.loads(out) if code == 0 and out.strip() else []
    label(pr, risk, current, run)
    if risk == "high":
        if "hold" not in current:
            run("pr", "edit", str(pr), "--add-label", "hold")
        comment_once(
            pr, sha,
            f"High risk ({'; '.join(reasons)[:500]}). Held for Curtis to review and merge ({sha[:7]}).",
            run,
        )
        return False, f"high risk: held for Curtis ({'; '.join(reasons)[:200]})"
    return True, f"{risk} risk: merging on green CI"


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 3 and args[0] == "check":
        ok, reason = check(args[1], args[2])
        print(reason)
        raise SystemExit(0 if ok else 1)
    if args == ["recheck"]:
        print("No automatic recheck needed (high-risk PRs wait for Curtis).")
        raise SystemExit(0)
    raise SystemExit("Usage: risk_gate.py check <pr> <sha> | recheck")


if __name__ == "__main__":
    main()
