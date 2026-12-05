#!/bin/sh
# Follow a local git repo in Dieter: installs a post-commit hook that posts each commit's subject (never files).
# Usage: scripts/track_repo.sh <path to the repo> [repo name]   (the name defaults to the folder name)
# The token lives in ~/.dieter/token (make one on Dieter's Tracked repos page); it's never put in the repo.
set -e
repo_path="${1:?Usage: track_repo.sh <path to the repo> [repo name]}"
here=$(cd "$(dirname "$0")" && pwd)
top=$(git -C "$repo_path" rev-parse --show-toplevel)
name="${2:-$(basename "$top")}"
case "$name" in *[!A-Za-z0-9._-]*|"") echo "Repo name can only have letters, numbers, . _ -" >&2; exit 1;; esac
hook="$(git -C "$repo_path" rev-parse --git-path hooks)/post-commit"
case "$hook" in /*|[A-Za-z]:*) ;; *) hook="$top/$hook";; esac
mkdir -p "$(dirname "$hook")"
if [ -f "$hook" ] && grep -q ">>> dieter tracking" "$hook"; then
  echo "Already tracking $name."; exit 0
fi
[ -f "$hook" ] || printf '#!/bin/sh\n' > "$hook"
sed "s/__REPO__/$name/" "$here/dieter-post-commit.sh" >> "$hook"
chmod +x "$hook"
echo "Tracking $name: commits in $top now show up in Dieter."
[ -r "${USERPROFILE:-$HOME}/.dieter/token" ] || echo "Next: save your token from Dieter's Tracked repos page in ${USERPROFILE:-$HOME}/.dieter/token"
