"""Put Dieter's build workflow into one of his GitHub repos and set its secrets (Studio #71). Run from his PC.

    python scripts/install_claude_build.py DrEaston/calcium-explorer

Needs `gh` signed in with access to that repo, and these in the environment (the same values Dieter's own builds
use; they're passed to `gh secret set` on stdin and never printed): CLAUDE_CODE_OAUTH_TOKEN, DIETER_BUILD_TOKEN.
DIETER_URL defaults to https://askdieter.ai. It commits two files to the repo's default branch:
.github/workflows/claude-build.yml and .github/scripts/dieter_chat.py. Then add the repo to a project's `lives_in`
(github:owner/repo) in Dieter.
"""

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {".github/workflows/claude-build.yml": ROOT / "scripts" / "claude-build.yml",
         ".github/scripts/dieter_chat.py": ROOT / ".github" / "scripts" / "dieter_chat.py"}
SECRETS = ("CLAUDE_CODE_OAUTH_TOKEN", "DIETER_BUILD_TOKEN", "DIETER_URL")
DEFAULTS = {"DIETER_URL": "https://askdieter.ai"}
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def gh(*args, stdin=None):
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def put_file(repo, path, content):
    """Create or update one file on the default branch."""
    existing = subprocess.run(["gh", "api", f"repos/{repo}/contents/{path}"], capture_output=True, text=True)
    sha = json.loads(existing.stdout).get("sha") if existing.returncode == 0 else None
    fields = ["-f", f"message=Add Dieter's build workflow ({path})", "-f",
              "content=" + base64.b64encode(content).decode()]
    if sha:
        fields += ["-f", f"sha={sha}"]
    gh("api", "-X", "PUT", f"repos/{repo}/contents/{path}", *fields)


def main(argv):
    if len(argv) != 2 or not REPO.match(argv[1]):
        sys.exit("Usage: python scripts/install_claude_build.py <owner>/<repo>")
    repo = argv[1]
    values = {name: os.environ.get(name) or DEFAULTS.get(name) for name in SECRETS}
    missing = [name for name, value in values.items() if not value]
    if missing:
        sys.exit("Set these in the environment first: " + ", ".join(missing))
    for path, source in FILES.items():
        put_file(repo, path, source.read_bytes())
        print(f"Installed {path}")
    for name, value in values.items():
        gh("secret", "set", name, "--repo", repo, stdin=value)
        print(f"Set secret {name}")
    print(f"Done. Add github:{repo} as the project's lives_in in Dieter, and Start now will build there.")


if __name__ == "__main__":
    main(sys.argv)
