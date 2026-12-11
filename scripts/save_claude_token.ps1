# Run this yourself on the laptop, once a year (Studio #112). It makes Claude Code's one-year sign-in for
# background jobs and saves it in Windows Credential Manager as DieterClaudeToken, so Dieter's usage refresh can
# use it. Nothing is printed, logged or sent anywhere.
#
#   powershell -ExecutionPolicy Bypass -File scripts\save_claude_token.ps1
#
# Builds must never run this: the sign-in waits for you in the browser and a build ends before it finishes.

$ErrorActionPreference = "Stop"
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) { throw "Claude Code isn't installed on this PC." }

Write-Host "Step 1: a Claude sign-in page opens in your browser. Approve it."
Write-Host "        When it's done, this window shows a long token starting with sk-ant-oat. Copy it (select it, then Enter or Ctrl+C)."
& claude setup-token

Write-Host ""
Write-Host "Step 2: paste that token here. It stays hidden."
$secret = Read-Host "Claude token (hidden)" -AsSecureString
$blob = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try { $plain = ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($blob)).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($blob) }
if (-not $plain.StartsWith("sk-ant-")) { Remove-Variable plain; throw "That doesn't look like a Claude token. Nothing was saved; run this again." }
cmdkey /generic:DieterClaudeToken /user:dieter /pass:$plain | Out-Null
Remove-Variable plain
Write-Host "Saved. Dieter's background Claude usage refresh can use it now. Close this window."
