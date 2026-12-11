# Install Studio #112's low-cost Claude usage refresh for this Windows user.
# Run after scripts\save_claude_token.ps1. The refresh wakes every three hours while the laptop is available,
# and does no Claude work when a status-line reading arrived during the previous three hours.

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python -ErrorAction Stop).Source
$refresh = Join-Path $repo "scripts\refresh_claude_usage.py"
$action = New-ScheduledTaskAction -Execute $python -Argument ('"' + $refresh + '"') -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Hours 3) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "Dieter Claude usage refresh" -Description "Refresh Claude plan usage for Dieter" `
    -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Dieter Claude usage refresh"
Write-Host "Installed. Claude usage refreshes at most once every three hours while this laptop is awake."
