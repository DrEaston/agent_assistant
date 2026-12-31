# Installs the subscription-only Ask Deeter companion for the signed-in Windows user.
# Run: powershell -ExecutionPolicy Bypass -File scripts\install_ask_deeter_companion.ps1
param([string]$BillingEvidence = "")
$ErrorActionPreference = "Stop"
$taskName = "Dieter Ask companion"
$homeDir = Join-Path $env:LOCALAPPDATA "Dieter"
$python = (Get-Command python -ErrorAction Stop).Source
$runtime = Join-Path $homeDir "lab-runtime"
$runtimeScripts = Join-Path $runtime "scripts"
$companion = Join-Path $runtimeScripts "ask_deeter_companion.py"
$transport = Join-Path $homeDir "local_conversation_worker.py"
$reader = Join-Path $homeDir "read_device_token.ps1"

$codexCommand = Get-Command codex -ErrorAction SilentlyContinue
if ($codexCommand) {
  $codex = $codexCommand.Source
} else {
  $codexPackage = Get-AppxPackage OpenAI.Codex -ErrorAction SilentlyContinue
  $codex = if ($codexPackage) { Join-Path $codexPackage.InstallLocation "app\resources\codex.exe" } else { "" }
}
if (-not $codex -or -not (Test-Path $codex)) {
  throw "Codex wasn't found on PATH or in the Codex desktop app. Install Codex, sign in with ChatGPT, then rerun this installer."
}
if (-not (Test-Path $reader)) {
  throw "Dieter's device credential is not installed. Install the Codex worker with a device token first."
}
if (-not $BillingEvidence) {
  $BillingEvidence = (Read-Host "Which ChatGPT plan pays for this companion? (short note, for example: ChatGPT Plus)").Trim()
}
if (-not $BillingEvidence) { throw "A short ChatGPT plan note is required; no provider request was made." }

New-Item -ItemType Directory -Force $homeDir | Out-Null
# Keep the package layout the same as a checkout. Copy code only.
$chat = Join-Path $runtime "core\chat"
New-Item -ItemType Directory -Force $runtimeScripts, $chat | Out-Null
foreach ($name in @("ask_deeter_bakeoff", "calcium_bakeoff")) {
  $destination = Join-Path $runtimeScripts $name
  New-Item -ItemType Directory -Force $destination | Out-Null
  Copy-Item (Join-Path $PSScriptRoot "$name\*.py") $destination -Force
}
foreach ($file in @("lab_recipes.py", "lab_scoring.py", "lab_crash.py", "lab_trials.py", "__init__.py")) {
  Copy-Item (Join-Path $PSScriptRoot "..\core\chat\$file") $chat -Force
}
Copy-Item (Join-Path $PSScriptRoot "..\core\__init__.py") (Join-Path $runtime "core") -Force
foreach ($file in @("research_probe.py", "lab_runner.py", "lab_evidence.py", "lab_backup.py", "research_artifacts.py", "local_conversation_worker.py")) {
  Copy-Item (Join-Path $PSScriptRoot $file) $runtimeScripts -Force
}
Copy-Item (Join-Path $PSScriptRoot "ask_deeter_companion.py") $companion -Force
Copy-Item (Join-Path $PSScriptRoot "local_conversation_worker.py") $transport -Force

Write-Host "Checking the ChatGPT sign-in and detecting the model with one bounded read-only turn..."
$verifyText = & $python $transport --verify --eligible-local-host --billing-evidence $BillingEvidence --codex-path $codex 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) {
  try { $reason = ($verifyText | ConvertFrom-Json).reason } catch { $reason = "Codex verification failed." }
  throw "$reason Sign in to the Codex desktop app with ChatGPT, then rerun this installer."
}
try { $verification = $verifyText | ConvertFrom-Json } catch { throw "Codex verification returned an unreadable result." }
if ($verification.status -ne "verified" -or -not $verification.model) { throw "Codex did not report a verified model." }
$model = $verification.model

# Read only literal assignments. Never execute the previous launcher.
function Get-LabAssignments($LauncherPath) {
  $keys = @('DIETER_CALCIUM_P4_MOVIE', 'DIETER_KIWI_CASES', 'DIETER_KIWI_BASE',
            'DIETER_KIWI_A_MODEL', 'DIETER_KIWI_A_URL', 'DIETER_KIWI_B_URL',
            'DIETER_KIWI_B_MODEL', 'DIETER_LAB_PYTHON',
            'DIETER_KIWI_GGUF', 'DIETER_KIWI_LLAMA_SERVER')
  $saved = @{}
  if (Test-Path -LiteralPath $LauncherPath) {
    foreach ($line in Get-Content -LiteralPath $LauncherPath -Encoding UTF8) {
      if ($line -match '^\s*\$env:(\w+)\s*=\s*(?:''((?:[^'']|'''')*)''|"([^"$`]*)")\s*;?\s*(?:#.*)?$' -and
          $keys -contains $Matches[1]) {
        $saved[$Matches[1]] = ([string]$Matches[2]).Replace("''", "'") + $Matches[3]
      }
    }
  }
  foreach ($key in $keys) {
    $value = [Environment]::GetEnvironmentVariable($key, 'Process')
    if (!$value) { $value = [Environment]::GetEnvironmentVariable($key, 'User') }
    if (!$value) { $value = $saved[$key] }
    if ($value) { '$env:' + $key + " = '" + $value.Replace("'", "''") + "'" }
  }
}

$launcher = Join-Path $homeDir "run_ask_deeter_companion.ps1"
$labAssignments = (Get-LabAssignments $launcher) -join [Environment]::NewLine
@"
$labAssignments
`$env:DIETER_DEVICE_TOKEN = (& "$reader")
if (-not `$env:DIETER_DEVICE_TOKEN) { throw "Dieter's device credential is unavailable." }
& "$python" "$companion" --url https://askdieter.ai --model "$model" --billing-evidence "$BillingEvidence"
"@ | Set-Content $launcher -Encoding UTF8

Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -and $_.CommandLine.Contains("ask_deeter_companion.py") -and $_.ProcessId -ne $PID } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Days 0) `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $taskName

Write-Host "Installed $taskName with model $model. It starts now and whenever you sign in."
Write-Host "Check: Get-ScheduledTask -TaskName '$taskName' | Get-ScheduledTaskInfo"
Write-Host "Stop:  Stop-ScheduledTask -TaskName '$taskName'"
