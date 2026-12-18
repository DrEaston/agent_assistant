"""Keep open pull requests current with main (docs/build_collision_plan.md, phase 2).

Run by .github/workflows/refresh-prs.yml whenever main moves, and on a schedule. For each open pull request from this
repository (held and draft ones too: `hold` stops merging, not maintenance):
- behind main and clean: ask GitHub to update the branch, once, so ci reruns on the new head;
- conflicted: label it `needs-refresh` and comment once, so an agent merges main in and resolves it inside its claims;
- up to date: remove a stale `needs-refresh` label.
Without a token that can start ci (REFRESH_CAN_RUN_CI), a behind branch is only labelled: updating it with the
workflow's own token would leave the new head with no tests, and it could never merge.
Never modifies a fork's pull request.
"""
import json
import os
import subprocess
import time

LABEL = "needs-refresh"
CONFLICT_NOTE = ("Main moved and this branch now conflicts with it. An agent should merge `origin/main` into the "
                 "branch, resolve only files this work claimed, run the full tests and push.")
BEHIND_NOTE = "Main moved and this branch is behind it. It needs main merged in and the tests rerun."


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    return result.returncode, result.stdout


def plan(pull):
    """What to do with one pull request: update, flag (conflict or behind), clear, or skip."""
    if pull.get("isCrossRepository"):
        return "skip"
    state = (pull.get("mergeStateStatus") or "").upper()
    flagged = any(label.get("name") == LABEL for label in pull.get("labels", []))
    if state == "DIRTY":
        return "flag-conflict"
    # GitHub only says BEHIND when branch protection requires up-to-date branches. merge_gate.py always requires
    # main to be merged in, so a CLEAN/BLOCKED/UNSTABLE branch that lacks main's head is behind too (PR #562, Dec 15).
    if state == "BEHIND" or (pull.get("behindBy") or 0) > 0:
        return "update"
    if state in ("UNKNOWN", ""):
        return "skip"
    return "clear" if flagged else "skip"


def refreshed_head(number, previous_head, run=gh, pause=time.sleep, attempts=30):
    """Wait for GitHub's eventually consistent PR view to expose the update-branch head."""
    for attempt in range(attempts):
        code, head = run("pr", "view", str(number), "--json", "headRefOid", "--jq", ".headRefOid")
        head = head.strip() if code == 0 else ""
        if head and head != previous_head:
            return head
        if attempt + 1 < attempts:
            pause(1)
    return ""


def refresh(pulls, run=gh, can_run_ci=False, pause=time.sleep):
    """Apply plan() to each pull request; returns {number: action taken}."""
    done = {}
    for pull in pulls:
        number = str(pull["number"])
        action = plan(pull)
        flagged = any(label.get("name") == LABEL for label in pull.get("labels", []))
        if action == "update" and not can_run_ci:
            action = "flag-behind"
        if action == "update":
            code, _ = run("api", "-X", "PUT", f"repos/{{owner}}/{{repo}}/pulls/{number}/update-branch")
            if code != 0:
                action = "flag-conflict"  # GitHub could not merge cleanly after all
            else:
                # update-branch done with GITHUB_TOKEN deliberately emits no pull_request event. Read the new
                # exact head, then explicitly run the trusted-main risk check and ci for that head. Without the
                # risk check, a refreshed high-risk pull never enters the independent-review queue.
                branch = str(pull.get("headRefName") or "")
                head = refreshed_head(number, str(pull.get("headRefOid") or ""), run, pause)
                if branch and head:
                    run("workflow", "run", "risk-label.yml", "--ref", "main",
                        "-f", f"pr={number}", "-f", f"head_sha={head}")
                    run("workflow", "run", "ci.yml", "--ref", branch)
                if flagged:
                    run("pr", "edit", number, "--remove-label", LABEL)
        if action in ("flag-conflict", "flag-behind") and not flagged:
            run("pr", "edit", number, "--add-label", LABEL)
            run("pr", "comment", number, "--body",
                CONFLICT_NOTE if action == "flag-conflict" else BEHIND_NOTE)
        elif action == "clear":
            run("pr", "edit", number, "--remove-label", LABEL)
        if action != "skip":
            done[number] = action
    return done


def behind_by(pull, run=gh):
    """Commits on the base branch the pull request's head lacks (0 if unknown)."""
    base, head = pull.get("baseRefName") or "main", pull.get("headRefOid")
    if not head or pull.get("isCrossRepository"):
        return 0
    code, out = run("api", f"repos/{{owner}}/{{repo}}/compare/{base}...{head}", "--jq", ".behind_by")
    try:
        return int(out.strip()) if code == 0 else 0
    except ValueError:
        return 0


def main():
    code, out = gh("pr", "list", "--state", "open", "--limit", "100",
                   "--json", "number,headRefName,headRefOid,baseRefName,isCrossRepository,mergeStateStatus,labels")
    if code != 0:
        raise SystemExit("could not list pull requests")
    pulls = json.loads(out or "[]")
    for pull in pulls:
        pull["behindBy"] = behind_by(pull)
    done = refresh(pulls, can_run_ci=os.environ.get("REFRESH_CAN_RUN_CI") == "true")
    for number, action in sorted(done.items(), key=lambda item: int(item[0])):
        print(f"#{number}: {action}")
    if not done:
        print("Nothing to refresh.")


if __name__ == "__main__":
    main()
