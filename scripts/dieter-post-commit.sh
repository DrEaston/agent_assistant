# >>> dieter tracking (installed by scripts/track_repo; remove this block to stop) >>>
# Tells Dieter the subject of each commit (never the files): in the background, so it can't slow or fail a commit.
(
  home="${USERPROFILE:-$HOME}"
  [ -r "$home/.dieter/token" ] || exit 0
  token=$(tr -d ' \r\n' < "$home/.dieter/token")
  url=$(tr -d ' \r\n' < "$home/.dieter/url" 2>/dev/null)
  [ -n "$url" ] || url="https://askdieter.ai"
  repo="__REPO__"
  esc() { printf '%s' "$1" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g'; }
  subject=$(esc "$(git log -1 --format=%s)")
  sha=$(git log -1 --format=%H)
  branch=$(esc "$(git rev-parse --abbrev-ref HEAD)")
  files=$(git diff-tree --no-commit-id --name-only -r HEAD | wc -l | tr -d ' ')
  when=$(git log -1 --format=%ct)
  curl -s -m 15 -o /dev/null -X POST "$url/api/projects/activity" \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    --data-binary "{\"repo\":\"$repo\",\"branch\":\"$branch\",\"commits\":[{\"subject\":\"$subject\",\"sha\":\"$sha\",\"files_changed\":${files:-0},\"timestamp\":${when:-0}}]}"
) >/dev/null 2>&1 &
# <<< dieter tracking <<<
