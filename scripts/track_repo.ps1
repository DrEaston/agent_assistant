# Follow a local git repo in Dieter: installs a post-commit hook that posts each commit's subject (never files).
# Usage: powershell -File scripts\track_repo.ps1 -Path C:\path\to\repo [-Name repo-name] [-Token dtr_...]
# The token is kept in %USERPROFILE%\.dieter\token (make one on Dieter's Tracked repos page), never in the repo.
param(
  [Parameter(Mandatory = $true)][string]$Path,
  [string]$Name = "",
  [string]$Token = ""
)
$ErrorActionPreference = "Stop"
$top = (git -C $Path rev-parse --show-toplevel).Trim()
if (-not $Name) { $Name = Split-Path $top -Leaf }
if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { throw "Repo name can only have letters, numbers, . _ -" }
if ($Token) {
  $dir = Join-Path $env:USERPROFILE ".dieter"
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  Set-Content -Path (Join-Path $dir "token") -Value $Token -NoNewline
}
$hookPath = (git -C $top rev-parse --git-path hooks/post-commit).Trim()
if (-not [System.IO.Path]::IsPathRooted($hookPath)) { $hookPath = Join-Path $top $hookPath }
New-Item -ItemType Directory -Force -Path (Split-Path $hookPath) | Out-Null
$existing = if (Test-Path $hookPath) { Get-Content $hookPath -Raw } else { "" }
if ($existing -match ">>> dieter tracking") { Write-Output "Already tracking $Name."; exit 0 }
$block = (Get-Content (Join-Path $PSScriptRoot "dieter-post-commit.sh") -Raw).Replace("__REPO__", $Name)
if (-not $existing) { $existing = "#!/bin/sh`n" }
# Git for Windows runs hooks with its own sh, so the hook is the same shell script, with Unix line endings.
[System.IO.File]::WriteAllText($hookPath, (($existing + $block) -replace "`r`n", "`n"), (New-Object System.Text.UTF8Encoding($false)))
Write-Output "Tracking ${Name}: commits in $top now show up in Dieter."
if (-not (Test-Path (Join-Path $env:USERPROFILE ".dieter\token"))) { Write-Output "Next: pass -Token with the token from Dieter's Tracked repos page." }
