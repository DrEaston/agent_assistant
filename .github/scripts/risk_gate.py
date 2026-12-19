"""Risk gate for the automerge workflow (Studio #224 phase 3, docs/merge_risk_plan.md).

    python .github/scripts/risk_gate.py check <pr> <sha>   run right before a merge: exit 0 to merge, 1 to hold
    python .github/scripts/risk_gate.py recheck            scheduled: re-run ci for reviewed high-risk pull requests

check labels the pull request risk-low, risk-normal or risk-high from its diff (merge_risk.py) and asks Dieter
(/chat/api/pr-merge-check) whether that exact commit may merge. low and normal merge on green. high merges only with a
passing independent review of that commit; until then it gets one comment per commit saying so. If Dieter can't be
reached, low and normal still merge and high waits. recheck re-runs ci for a high-risk pull request once Dieter says
its review passed, so the normal automerge run (which runs this check again) merges it.
"""

import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_risk  # noqa: E402

DIETER = os.environ.get("DIETER_URL", "https://askdieter.ai")
LABELS = {"low": "0e8a16", "normal": "fbca04", "high": "d93f0b"}
MARKER = "<!-- dieter-risk-gate:{sha} -->"


def gh(*args, stdin=None):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, input=stdin)
    return result.returncode, result.stdout


def ask_dieter(pr, sha, risk, reasons, fingerprint="", parents=None, builder_role="", token=None,
               opener=urllib.request.urlopen):
    """Dieter's answer as a dict, or None when it can't be reached or refuses."""
    token = token if token is not None else os.environ.get("DIETER_BUILD_TOKEN", "")
    body = json.dumps({"pr": int(pr), "head_sha": sha, "risk": risk, "reasons": reasons,
                       "diff_fingerprint": fingerprint, "parents": parents or [],
                       "builder_role": builder_role}).encode()
    request = urllib.request.Request(f"{DIETER}/chat/api/pr-merge-check", data=body, method="POST",
                                     headers={"X-Dieter-Build": token, "Content-Type": "application/json"})
    try:
        with opener(request, timeout=20) as response:
            return json.loads(response.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def diff_fingerprint(diff):
    """Hash the pull request's own changed lines, ignoring git object ids and hunk line numbers."""
    kept = []
    for line in str(diff or "").splitlines():
        if line.startswith(("diff --git ", "--- ", "+++ ")):
            kept.append(line)
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            kept.append(line)
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()


def commit_parents(sha, run=gh):
    code, out = run("api", f"repos/{{owner}}/{{repo}}/commits/{sha}", "--jq", "[.parents[].sha]")
    try:
        return json.loads(out) if code == 0 else []
    except (TypeError, ValueError):
        return []


def backfill_provider_anchors(pr, run=gh, ask=ask_dieter):
    """Record the missing PR-diff fingerprint immediately before an old bot refresh merge.

    Refreshes created before Studio #267 did not save fingerprints for their provider-authored parent.  GitHub's
    compare diff against the merge's trusted main parent reconstructs that exact PR diff; the live resolver still
    verifies the second parent is in main before using the record.
    """
    code, out = run("api", "--paginate", "--slurp",
                    f"repos/{{owner}}/{{repo}}/pulls/{pr}/commits?per_page=100")
    try:
        pages = json.loads(out) if code == 0 else []
    except (TypeError, ValueError):
        return []
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        return []
    commits = [item for page in pages for item in page if isinstance(item, dict)]
    by_sha = {str(item.get("sha") or "").lower(): item for item in commits}
    recorded = []
    for item in commits:
        login = str((item.get("author") or {}).get("login") or "").lower()
        parents = [str(parent.get("sha") or "").lower() for parent in item.get("parents") or []]
        if login != "github-actions[bot]" or len(parents) != 2:
            continue
        provider_commit = by_sha.get(parents[0]) or {}
        provider_login = str((provider_commit.get("author") or {}).get("login") or "").lower()
        if provider_login not in ("claude", "chatgpt-codex-connector[bot]"):
            continue
        diff_code, diff = run("api", f"repos/{{owner}}/{{repo}}/compare/{parents[1]}...{parents[0]}",
                              "-H", "Accept: application/vnd.github.v3.diff")
        if diff_code != 0:
            continue
        fingerprint = diff_fingerprint(diff)
        if not fingerprint:
            continue
        role = "claude" if provider_login == "claude" else "codex"
        answer = ask(pr, parents[0], "high", [], fingerprint,
                     [str(parent.get("sha") or "").lower() for parent in provider_commit.get("parents") or []],
                     role)
        if answer is not None:
            recorded.append(parents[0])
    return recorded


def decide(risk, answer):
    """(may_merge, reason) from the risk level and Dieter's answer (None when unreachable)."""
    if answer is None:
        if risk == "high":
            return False, "high risk and Dieter couldn't be reached to confirm a review"
        return True, f"{risk} risk; Dieter unreachable, merging on green"
    if answer.get("ok"):
        return True, answer.get("reason") or f"{risk} risk"
    return False, answer.get("reason") or "held by the merge check"


def label(pr, risk, current, run=gh):
    for level, colour in LABELS.items():
        run("label", "create", f"risk-{level}", "--color", colour, "--force",
            "--description", f"Merge risk: {level} (Studio #224)")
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


def check(pr, sha, run=gh, ask=ask_dieter):
    diff_code, diff = run("pr", "diff", str(pr))
    paths, added = merge_risk.parse_diff(diff if diff_code == 0 else "")
    risk, reasons = merge_risk.classify(paths, added)
    code, out = run("pr", "view", str(pr), "--json", "labels", "--jq", "[.labels[].name]")
    current = json.loads(out) if code == 0 and out.strip() else []
    label(pr, risk, current, run)
    fingerprint = diff_fingerprint(diff) if diff_code == 0 else ""
    answer = ask(pr, sha, risk, reasons, fingerprint, commit_parents(sha, run))
    ok, reason = decide(risk, answer)
    if not ok and risk == "high":
        comment_once(pr, sha, (
            f"High risk ({'; '.join(reasons)[:500]}). This merges only after an independent review of {sha[:7]} by "
            f"an agent from a different provider than the one that built it (pr_review_submit). Now: {reason}."),
            run)
    return ok, f"{risk} risk: {reason}"


def recheck(run=gh, ask=ask_dieter):
    """Re-run ci for each open high-risk pull request whose head commit has now passed review."""
    code, out = run("pr", "list", "--state", "open", "--label", "risk-high", "--json",
                    "number,headRefOid,headRefName,isDraft,labels")
    rerun = []
    for pull in json.loads(out) if code == 0 and out.strip() else []:
        names = [item.get("name") for item in pull.get("labels", [])]
        if pull.get("isDraft") or "hold" in names:
            continue
        backfill_provider_anchors(pull["number"], run, ask)
        diff_code, diff = run("pr", "diff", str(pull["number"]))
        fingerprint = diff_fingerprint(diff) if diff_code == 0 else ""
        answer = ask(pull["number"], pull["headRefOid"], "high", [], fingerprint,
                     commit_parents(pull["headRefOid"], run))
        if not (answer or {}).get("ok"):
            continue
        code, runs = run("api", f"repos/{{owner}}/{{repo}}/actions/workflows/ci.yml/runs?head_sha={pull['headRefOid']}"
                         "&per_page=1", "--jq", ".workflow_runs[0].id // empty")
        if code == 0 and runs.strip():
            run("api", "-X", "POST", f"repos/{{owner}}/{{repo}}/actions/runs/{runs.strip()}/rerun")
            rerun.append(pull["number"])
    return rerun


def main(argv):
    if len(argv) >= 3 and argv[0] == "check":
        ok, reason = check(argv[1], argv[2])
        print(reason)
        return 0 if ok else 1
    if argv and argv[0] == "recheck":
        print(json.dumps({"rerun": recheck()}))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
