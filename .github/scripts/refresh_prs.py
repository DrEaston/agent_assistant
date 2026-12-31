"""Keep ready pull requests mergeable as main moves (Studio #492).

Run by .github/workflows/refresh-prs.yml when main moves, when ci finishes, and on a schedule.

- Conflicted (DIRTY) pull requests get the `needs-refresh` label and one note, as before.
- A pull request that is ready to merge except that it is behind main gets main merged in: not a draft, not
  labelled `hold` or `risk-high` (nor high risk by merge_risk.py), no conflicts, and ci passed on its current
  head. merge_gate.py refuses a branch that lacks main, so without this it waits for someone to update it.
- Everything else (drafts, held or high-risk pull requests, pending or failing ci) is left alone. That keeps the
  update to the few pull requests that are about to merge. Updating every open branch on every push to main once
  made 15-21 bot merge commits per pull request (removed in #653).

The update merges main into the branch with GitHub's update-branch API and `expected_head_sha`, so it never
overwrites a push and never force-pushes. When the PR's own changes are the same before and after, any review of
it still applies. A pull request that asked for an independent review gets a note saying so, or, when its changes
differ, goes back to draft so it is reviewed again. Never modifies a fork's pull request.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_risk  # noqa: E402

LABEL = "needs-refresh"
SKIP_LABELS = {"hold", "risk-high"}
REVIEW_MARKER = "independent review"
CONFLICT_NOTE = (
    "Main moved and this branch now conflicts with it. Merge `origin/main` into the "
    "branch, resolve the conflict, run the tests and push."
)
SAME_NOTE = ("Brought up to date with main automatically. This pull request's own changes are identical before "
             "and after (only main's commits came in), so the earlier review of `{old}` still applies to `{new}`.")
CHANGED_NOTE = ("Could not verify a main-only update from `{old}` to `{new}`. Left in draft. "
                "Review the latest commit again before marking it ready.")


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    return result.returncode, result.stdout


def _labels(pull):
    return {label.get("name") for label in pull.get("labels", [])}


def _checks_passed(pull):
    """True when the `ci` workflow finished green on the current head. merge_gate.py waits on ci alone."""
    runs = [check for check in pull.get("statusCheckRollup") or [] if check.get("workflowName") == "ci"]
    return bool(runs) and all(
        (check.get("status") or "").upper() == "COMPLETED" and (check.get("conclusion") or "").upper() == "SUCCESS"
        for check in runs
    )


def _behind(pull):
    # GitHub says BEHIND only when branch protection requires up-to-date branches. merge_gate.py always
    # requires main, so a branch that GitHub's compare reports as behind counts too.
    return (pull.get("mergeStateStatus") or "").upper() == "BEHIND" or (pull.get("behindBy") or 0) > 0


def plan(pull):
    """What to do with one pull request: flag-conflict, update, clear, or skip."""
    if pull.get("isCrossRepository"):
        return "skip"
    if (pull.get("baseRefName") or "main") != "main":
        # merge_gate.py and automerge only merge into main; leave stacked pull requests to their owners.
        return "skip"
    state = (pull.get("mergeStateStatus") or "").upper()
    labels = _labels(pull)
    if state == "DIRTY":
        return "flag-conflict"
    if state in ("UNKNOWN", ""):
        return "skip"
    if (_behind(pull) and not pull.get("isDraft") and not labels & SKIP_LABELS
            and pull.get("risk") != "high" and _checks_passed(pull)):
        return "update"
    return "clear" if LABEL in labels else "skip"


def main_only(old, new, repo="."):
    """Verify the actual merge, never a partial file list or a moving pull request diff."""
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (old, new)):
        return False

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo)

    def changes(base, head):
        return git("diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv",
                   f"{base}...{head}", "--")

    try:
        # Only reviewed PRs need history. Fetch objects without checking out or executing PR code.
        depth = ["--unshallow"] if git("rev-parse", "--is-shallow-repository").strip() == b"true" else []
        git("fetch", "--quiet", "--no-tags", *depth, "origin", "refs/heads/main", old, new)
        parents = git("rev-list", "--parents", "-1", new).decode().split()
        if len(parents) != 3 or parents[1] != old:
            return False
        # Main can advance again during the update. Pin both diffs to the main commit actually merged.
        base = parents[2]
        git("merge-base", "--is-ancestor", base, "FETCH_HEAD")
        before = changes(base, old)
        return bool(before) and before == changes(base, new)
    except (OSError, subprocess.CalledProcessError):
        return False


def _wait_for_head(number, old_head, run=gh, pause=time.sleep, attempts=30):
    """GitHub's view of the pull request catches up a few seconds after update-branch."""
    for attempt in range(attempts):
        code, head = run("pr", "view", str(number), "--json", "headRefOid", "--jq", ".headRefOid")
        head = head.strip() if code == 0 else ""
        if head and head != old_head:
            return head
        if attempt + 1 < attempts:
            pause(2)
    return ""


def update(pull, run=gh, can_run_ci=False, pause=time.sleep):
    """Bring one ready pull request up to date. Returns what happened."""
    number = str(pull["number"])
    old_head = pull.get("headRefOid") or ""
    reviewed = REVIEW_MARKER in (pull.get("body") or "").lower()
    # Block automerge until we have proved that the review still applies, even if the job stops mid-update.
    if reviewed and run("pr", "ready", number, "--undo")[0]:
        return "draft-failed"
    code, _ = run("api", "-X", "PUT", f"repos/{{owner}}/{{repo}}/pulls/{number}/update-branch",
                  "-f", f"expected_head_sha={old_head}")
    if code != 0:
        if reviewed:
            run("pr", "comment", number, "--body", "Update failed. Check the latest commit before leaving draft.")
        return "update-failed"
    new_head = _wait_for_head(number, old_head, run, pause)
    if not new_head:
        if reviewed:
            run("pr", "comment", number, "--body", "Update still pending. Review the new commit before leaving draft.")
        return "update-pending"
    if reviewed:
        if not main_only(old_head, new_head) or _wait_for_head(number, old_head, run, attempts=1) != new_head:
            if run("pr", "comment", number, "--body", CHANGED_NOTE.format(old=old_head, new=new_head))[0]:
                return "review-note-failed"
            return "updated-needs-review"
        if run("pr", "comment", number, "--body", SAME_NOTE.format(old=old_head, new=new_head))[0]:
            return "review-note-failed"
        if run("pr", "ready", number)[0]:
            return "ready-failed"
    if not can_run_ci:
        # This workflow's own token doesn't start ci on the new head; a dispatched run does.
        if run("workflow", "run", "ci.yml", "--ref", pull.get("headRefName") or "")[0]:
            return "ci-dispatch-failed"
    return "updated"


def refresh(pulls, run=gh, can_run_ci=False, pause=time.sleep):
    """Apply plan() to each pull request; returns {number: action taken}."""
    done = {}
    for pull in pulls:
        number = str(pull["number"])
        action = plan(pull)
        flagged = LABEL in _labels(pull)
        if action == "flag-conflict" and not flagged:
            run("pr", "edit", number, "--add-label", LABEL)
            run("pr", "comment", number, "--body", CONFLICT_NOTE)
        elif action == "clear":
            run("pr", "edit", number, "--remove-label", LABEL)
        elif action == "update":
            if flagged:
                run("pr", "edit", number, "--remove-label", LABEL)
            action = update(pull, run, can_run_ci, pause)
        if action != "skip":
            done[number] = action
    return done


def _behind_by(number, base, head):
    code, out = gh("api", f"repos/{{owner}}/{{repo}}/compare/{base}...{head}", "--jq", ".behind_by")
    try:
        return int(out.strip()) if code == 0 else 0
    except ValueError:
        return 0


def _risk(number):
    """merge_risk's level for the pull request's diff, read fresh (its risk label can lag behind ci)."""
    code, diff = gh("pr", "diff", str(number))
    if code != 0:
        return "high"
    paths, added = merge_risk.parse_diff(diff)
    return merge_risk.classify(paths, added)[0]


def main():
    code, out = gh(
        "pr", "list", "--state", "open", "--limit", "100",
        "--json", "number,headRefName,headRefOid,baseRefName,isCrossRepository,isDraft,mergeStateStatus,"
                  "labels,statusCheckRollup,body",
    )
    if code != 0:
        raise SystemExit("could not list pull requests")
    pulls = json.loads(out or "[]")
    for pull in pulls:
        # Only ready, green candidates need the extra call; it tells behind apart from merely blocked.
        if (not pull.get("isDraft") and not pull.get("isCrossRepository") and not _labels(pull) & SKIP_LABELS
                and _checks_passed(pull)):
            pull["behindBy"] = _behind_by(pull["number"], pull.get("baseRefName") or "main", pull["headRefOid"])
            if _behind(pull):
                pull["risk"] = _risk(pull["number"])
    done = refresh(pulls, can_run_ci=os.environ.get("REFRESH_CAN_RUN_CI") == "true")
    for number, action in sorted(done.items(), key=lambda item: int(item[0])):
        print(f"#{number}: {action}")
    if not done:
        print("Nothing to refresh.")
    if any(action.endswith("-failed") or action == "update-pending" for action in done.values()):
        raise SystemExit("Some pull requests could not be refreshed. Check the actions above.")


if __name__ == "__main__":
    main()
