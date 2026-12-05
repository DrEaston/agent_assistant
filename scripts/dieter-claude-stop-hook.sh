#!/bin/sh
# Optional Claude Code Stop hook: tells Dieter "Claude session ended in <repo>" with the last commit's subject.
# Add to ~/.claude/settings.json:
#   {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "sh /path/to/dieter-claude-stop-hook.sh"}]}]}}
# Runs in the background and never fails the session. Only repos set to "lives in local:<name>" in Dieter are noted.
(
  home="${USERPROFILE:-$HOME}"
  [ -r "$home/.dieter/token" ] || exit 0
  top=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
  repo=$(basename "$top")
  token=$(tr -d ' \r\n' < "$home/.dieter/token")
  url=$(tr -d ' \r\n' < "$home/.dieter/url" 2>/dev/null)
  [ -n "$url" ] || url="https://askdieter.ai"
  sha=$(git log -1 --format=%H 2>/dev/null)
  curl -s -m 15 -o /dev/null -X POST "$url/api/projects/activity" \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    --data-binary "{\"repo\":\"$repo\",\"kind\":\"session\",\"commits\":[{\"subject\":\"Claude session ended\",\"sha\":\"$sha-$(date +%s)\"}]}"
) >/dev/null 2>&1 &
exit 0
