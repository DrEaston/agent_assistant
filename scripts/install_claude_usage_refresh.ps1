# Compatibility cleanup for the old standalone refresh. Studio #192 moved refresh into the stable PC worker.

$ErrorActionPreference = "Stop"
Unregister-ScheduledTask -TaskName "Dieter Claude usage refresh" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Removed the old refresh task. The Dieter Codex worker now refreshes Claude usage."
