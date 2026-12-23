# Installs the subscription-only Ask Deeter companion for the signed-in Windows user.
# The device credential stays in Windows Credential Manager and is never placed on a process command line.
param(
  [string]$Model = "gpt-5.6-sol",
  [string]$BillingEvidence = "verified-chatgpt-subscription"
)
$ErrorActionPreference = "Stop"
$homeDir = Join-Path $env:LOCALAPPDATA "Dieter"
$python = (Get-Command python -ErrorAction Stop).Source
$companion = Join-Path $homeDir "ask_deeter_companion.py"
$transport = Join-Path $homeDir "local_conversation_worker.py"
$reader = Join-Path $homeDir "read_device_token.ps1"
if (-not (Test-Path $reader)) {
  throw "Dieter's device credential is not installed. Install the Codex worker with a device token first."
}

Copy-Item (Join-Path $PSScriptRoot "ask_deeter_companion.py") $companion -Force
Copy-Item (Join-Path $PSScriptRoot "local_conversation_worker.py") $transport -Force
$launcher = Join-Path $homeDir "run_ask_deeter_companion.ps1"
@"
`$env:DIETER_DEVICE_TOKEN = (& "$reader")
if (-not `$env:DIETER_DEVICE_TOKEN) { throw "Dieter's device credential is unavailable." }
& "$python" "$companion" --url https://askdieter.ai --model "$Model" --billing-evidence "$BillingEvidence"
"@ | Set-Content $launcher -Encoding UTF8

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Days 0) `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Stop-ScheduledTask -TaskName "Dieter Ask Deeter companion" -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName "Dieter Ask Deeter companion" -Action $action -Trigger $trigger `
  -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Dieter Ask Deeter companion"
Write-Host "Installed the subscription-only Ask Deeter companion. It starts when you sign in."
