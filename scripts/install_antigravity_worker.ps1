# Installs the local 1-slot Antigravity Dieter build worker on Windows.
# Reuses the existing Dieter Credential Manager helpers (read_token.ps1 / read_device_token.ps1)
# created by install_codex_worker.ps1 so no secrets are stored in plaintext.
# -PrepareOnly -InstallCli can install a missing CLI and verify the account
# and Studio without deploying the worker. -CheckOnly never installs anything.

param(
    [string]$WorkerHome = $env:DIETER_WORKER_HOME,
    [switch]$CheckOnly,
    [switch]$PrepareOnly,
    [switch]$InstallCli,
    [ValidatePattern("^gemini-[a-z0-9.-]+$")][string]$GeminiModel = "gemini-4-neon-high",
    [ValidatePattern("^(claude|gpt)-[a-z0-9.-]+$")][string]$FallbackModel = "claude-sonnet-5-5-high",
    [ValidateRange(35, 100)][int]$GeminiReserve = 35,
    [ValidateRange(15, 100)][int]$FallbackFloor = 15,
    [switch]$Gpu
)

$ErrorActionPreference = "Stop"
$defaultHome = Join-Path $env:LOCALAPPDATA "Dieter"
if (-not $WorkerHome) { $WorkerHome = $defaultHome }
$WorkerHome = [System.IO.Path]::GetFullPath($WorkerHome)
$taskName = "Dieter Antigravity worker"
# An inaccessible scheduler is not evidence of a missing task. Never replace an active worker.
$existing = Get-ScheduledTask -TaskPath "\" | Where-Object { $_.TaskName -eq $taskName }
$checksOnly = $CheckOnly -or $PrepareOnly
if ($existing -and $existing.State -ne "Ready" -and -not $checksOnly) {
    throw "The Antigravity task is running, disabled or unavailable. Left it unchanged."
}
$launcher = Join-Path $WorkerHome "run_antigravity_worker.ps1"
if ($existing) {
    # Never source a script or select credential helpers from a task argument.
    # Compare the registered launcher with the explicitly selected home.
    $actions = @($existing.Actions)
    if ($actions.Count -ne 1 -or $actions[0].Arguments -notmatch '(?:^|\s)-File\s+(?:"([^"]+)"|(\S+))\s*$') {
        throw "Cannot verify the existing Antigravity launcher. Task unchanged."
    }
    $registered = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    if ($registered -ne $launcher) {
        throw "Antigravity uses a different launcher. Verify its folder and specify -WorkerHome. Task unchanged."
    }
}
if (-not (Test-Path -LiteralPath $WorkerHome -PathType Container)) {
    throw "Select an existing worker home."
}

$sourceWorker = Join-Path $PSScriptRoot "antigravity_build_worker.py"
$destWorker = Join-Path $WorkerHome "antigravity_build_worker.py"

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
if (-not $agyExe -and $InstallCli -and -not $CheckOnly) {
    # Google's Windows installer verifies the platform manifest's SHA-512 before setup.
    $installer = Join-Path ([IO.Path]::GetTempPath()) ("agy-" + [guid]::NewGuid() + ".ps1")
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://antigravity.google/cli/install.ps1" -OutFile $installer
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer
        if ($LASTEXITCODE -ne 0) { throw "Antigravity CLI installation failed." }
    } finally {
        Remove-Item -LiteralPath $installer -ErrorAction SilentlyContinue
    }
    $agyExe = Join-Path $env:LOCALAPPDATA "agy\bin\agy.exe"
}
if (-not $agyExe -or -not (Test-Path -LiteralPath $agyExe -PathType Leaf)) {
    throw "Antigravity CLI missing. Use -InstallCli to install Google's CLI."
}

# Use the same home and models during installation and at logon. The CLI gets
# no worker credentials. A missing login is distinct from a failed quota probe.
$env:DIETER_AGY = $agyExe
$env:DIETER_WORKER_HOME = $WorkerHome
$env:DIETER_AGY_GEMINI_MODEL = $GeminiModel
$env:DIETER_AGY_FALLBACK_MODEL = $FallbackModel
$env:DIETER_AGY_GEMINI_RESERVE = $GeminiReserve
$env:DIETER_AGY_FALLBACK_FLOOR = $FallbackFloor
& $pythonExe $sourceWorker --preflight
if ($LASTEXITCODE -ne 0) { throw "Antigravity preflight failed. Worker and task unchanged." }

$helperHome = $WorkerHome
if (-not (Test-Path -LiteralPath (Join-Path $helperHome "read_token.ps1"))) {
    $helperHome = $defaultHome
}
$readToken = Join-Path $helperHome "read_token.ps1"
if (-not (Test-Path -LiteralPath $readToken -PathType Leaf)) {
    throw "Missing Dieter's Credential Manager helper."
}
$savedToken = $env:DIETER_BUILD_TOKEN
try {
    $env:DIETER_BUILD_TOKEN = (& $readToken)
    & $pythonExe $sourceWorker --probe
    if ($LASTEXITCODE -ne 0) { throw "Dieter dry run failed. Worker and task unchanged." }
} finally {
    $env:DIETER_BUILD_TOKEN = $savedToken
}
if ($checksOnly) {
    Write-Output "Checks passed. Existing task: $([bool]$existing). Worker and task unchanged."
    return
}
Copy-Item -LiteralPath $sourceWorker -Destination $destWorker -Force
$readDeviceToken = Join-Path $helperHome "read_device_token.ps1"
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
# Treat paths as literal data, including spaces, apostrophes and dollar signs.
function ConvertTo-LauncherLiteral([string]$Value) {
    return "'" + $Value.Replace("'", "''") + "'"
}
$launcherContent = @"
`$ErrorActionPreference = "Stop"
`$env:DIETER_WORKER_HOME = `$PSScriptRoot
Remove-Item Env:DIETER_DEVICE_TOKEN -ErrorAction SilentlyContinue
`$env:DIETER_BUILD_TOKEN = (& $(ConvertTo-LauncherLiteral $readToken))
`$env:DIETER_LOCAL_REPOS = $(ConvertTo-LauncherLiteral $localReposJson)
if (Test-Path -LiteralPath $(ConvertTo-LauncherLiteral $readDeviceToken)) {
    try { `$env:DIETER_DEVICE_TOKEN = (& $(ConvertTo-LauncherLiteral $readDeviceToken)) } catch { }
}
`$env:DIETER_AGY = $(ConvertTo-LauncherLiteral $agyExe)
`$env:DIETER_AGY_GEMINI_MODEL = "$GeminiModel"
`$env:DIETER_AGY_FALLBACK_MODEL = "$FallbackModel"
`$env:DIETER_AGY_GEMINI_RESERVE = "$GeminiReserve"
`$env:DIETER_AGY_FALLBACK_FLOOR = "$FallbackFloor"
`$env:DIETER_WORKER_GPU = "$gpuVal"
& $(ConvertTo-LauncherLiteral $pythonExe) $(ConvertTo-LauncherLiteral $destWorker)
exit `$LASTEXITCODE
"@
Set-Content -LiteralPath $launcher -Value $launcherContent -Encoding UTF8

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Output "Installed '$taskName' -> $launcher"
