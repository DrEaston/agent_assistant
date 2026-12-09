"""Final merge gate (docs/build_collision_plan.md, phase 3).

Used by the automerge workflow right before it merges. A pull request may merge only if
- its head is the exact commit ci tested,
- that head already contains the latest main (GitHub's compare shows it zero commits behind), and
- it is not on hold (a hold is never bypassed).
Prints "ok" and exits 0 to allow the merge; otherwise prints the reason and exits 1.
Claim coverage (changed paths vs. the build's claims) needs Dieter's server and is not checked here.
"""
import json
import subprocess
import sys


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    return result.returncode, result.stdout


def decide(pull, tested_sha, behind_by):
    """Return None if the merge may go ahead, else the reason it may not."""
    if any(label.get("name") == "hold" for label in pull.get("labels", [])):
        return "it is on hold"
    if pull.get("headRefOid") != tested_sha:
        return "it has newer commits than the ones ci tested"
    if behind_by is None:
        return "could not tell whether it contains the latest main"
    if behind_by > 0:
        return f"it is {behind_by} commit(s) behind main; main must be merged in and ci rerun"
    return None


def behind_by(sha, run=gh):
    code, out = run("api", f"repos/{{owner}}/{{repo}}/compare/main...{sha}", "--jq", ".behind_by")
    try:
        return int(out.strip()) if code == 0 else None
    except ValueError:
        return None


def main(number, tested_sha):
    code, out = gh("pr", "view", number, "--json", "headRefOid,labels")
    if code != 0:
        print("could not read the pull request")
        return 1
    reason = decide(json.loads(out), tested_sha, behind_by(tested_sha))
    print(reason or "ok")
    return 1 if reason else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
