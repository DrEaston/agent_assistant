# Installs the local 1-slot Antigravity Dieter build worker on Windows.
# Reuses the existing Dieter Credential Manager helpers (read_token.ps1 / read_device_token.ps1)
# created by install_codex_worker.ps1 so no secrets are stored in plaintext.

param(
    [string]$WorkerHome = "$env:LOCALAPPDATA\Dieter",
    [string]$GeminiModel = "gemini-4-neon-high",
    [string]$FallbackModel = "claude-sonnet-5-5-high",
    [int]$GeminiReserve = 35,
    [int]$FallbackFloor = 15,
    [switch]$Gpu
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $WorkerHome | Out-Null

$sourceWorker = Join-Path $PSScriptRoot "antigravity_build_worker.py"
$destWorker = Join-Path $WorkerHome "antigravity_build_worker.py"
Copy-Item -Force $sourceWorker $destWorker

$pythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $pythonExe) {
    $pythonExe = "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe"
}
if (-not (Test-Path $pythonExe)) {
    throw "Could not find python.exe."
}

$agyExe = (Get-Command agy.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $agyExe -and (Test-Path "$env:LOCALAPPDATA\agy\bin\agy.exe")) {
    $agyExe = "$env:LOCALAPPDATA\agy\bin\agy.exe"
}
if (-not $agyExe) {
    throw "Could not find agy.exe. Install Antigravity CLI first."
}

$readToken = Join-Path $WorkerHome "read_token.ps1"
if (-not (Test-Path $readToken)) {
    throw "Missing $readToken. Run install_codex_worker.ps1 first so Dieter's token helper is configured."
}

$readDeviceToken = Join-Path $WorkerHome "read_device_token.ps1"
$localRepos = @{}
foreach ($slug in @("dieter-research", "calcium-explorer", "residency-study")) {
    $candidate = Join-Path "$env:USERPROFILE\repos" $slug
    if (Test-Path (Join-Path $candidate ".git")) {
        $localRepos[$slug] = $candidate
    }
}
$localReposJson = ($localRepos | ConvertTo-Json -Compress)
if (-not $localReposJson) { $localReposJson = "{}" }

$gpuVal = if ($Gpu) { "1" } else { "0" }
$launcher = Join-Path $WorkerHome "run_antigravity_worker.ps1"
$launcherContent = @"
`$env:DIETER_BUILD_TOKEN = (& "$readToken")
`$env:DIETER_LOCAL_REPOS = '$localReposJson'
if (Test-Path "$readDeviceToken") {
    try { `$env:DIETER_DEVICE_TOKEN = (& "$readDeviceToken") } catch { }
}
`$env:DIETER_AGY = "$agyExe"
`$env:DIETER_AGY_GEMINI_MODEL = "$GeminiModel"
`$env:DIETER_AGY_FALLBACK_MODEL = "$FallbackModel"
`$env:DIETER_AGY_GEMINI_RESERVE = "$GeminiReserve"
`$env:DIETER_AGY_FALLBACK_FLOOR = "$FallbackFloor"
`$env:DIETER_WORKER_GPU = "$gpuVal"
& "$pythonExe" "$destWorker"
"@
Set-Content -Path $launcher -Value $launcherContent -Encoding UTF8

$taskName = "Dieter Antigravity worker"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Output "Installed '$taskName' -> $launcher"
