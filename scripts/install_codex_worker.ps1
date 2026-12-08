# Sets up the Codex build worker (docs/codex_fallback_plan.md): a scheduled task that starts at sign-in.
# Keeps DIETER_BUILD_TOKEN in the Windows credential store (never in a file or the repo). It reads it from Google
# Cloud (dieter-build-token) when gcloud is signed in, or asks you to paste it.
# Needs: Python, git, gh (signed in) and Codex (the desktop app or the CLI, signed in with ChatGPT) on this PC.
# Run it with:  powershell -ExecutionPolicy Bypass -File scripts\install_codex_worker.ps1
param([switch]$Interactive, [string]$DeviceToken = "")
$ErrorActionPreference = "Stop"
$home_dir = Join-Path $env:LOCALAPPDATA "Dieter"
New-Item -ItemType Directory -Force $home_dir | Out-Null
# The task runs its own copy, so it keeps working when this checkout moves or is cleaned up.
$worker = Join-Path $home_dir "codex_build_worker.py"
Copy-Item (Join-Path $PSScriptRoot "codex_build_worker.py") $worker -Force
$python = (Get-Command python -ErrorAction Stop).Source

$plain = ""
if (Get-Command gcloud -ErrorAction SilentlyContinue) {
  try { $plain = (& gcloud secrets versions access latest --secret dieter-build-token 2>$null | Out-String).Trim() } catch { $plain = "" }
}
if (-not $plain) {
  $secret = Read-Host "Paste DIETER_BUILD_TOKEN (hidden)" -AsSecureString
  $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
  try { $plain = ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($b)).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
if (-not $plain) { throw "No DIETER_BUILD_TOKEN." }
cmdkey /generic:DieterBuildToken /user:dieter /pass:$plain | Out-Null
Remove-Variable plain
if ($DeviceToken) {
  cmdkey /generic:DieterDeviceToken /user:dieter /pass:$DeviceToken | Out-Null
}
if (-not $DeviceToken) {
  Write-Host "Make a device token in Dieter under Assistant > Tracked repos, then paste it here."
  $deviceSecret = Read-Host "Paste the Dieter device token (hidden; leave blank to add later)" -AsSecureString
  $deviceBlob = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($deviceSecret)
  try { $DeviceToken = ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($deviceBlob)).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($deviceBlob) }
  if ($DeviceToken) { cmdkey /generic:DieterDeviceToken /user:dieter /pass:$DeviceToken | Out-Null }
}
Remove-Variable DeviceToken -ErrorAction SilentlyContinue

# Reads the token back from the credential store (CREDENTIALW on 64-bit Windows: blob size at 32, blob at 40).
@'
Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class C{[DllImport("advapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)]public static extern bool CredReadW(string t,int ty,int f,out IntPtr p);}'
$p=[IntPtr]::Zero
if (-not [C]::CredReadW("DieterBuildToken",1,0,[ref]$p)) { throw "The Dieter build token isn't in the credential store." }
$s=[Runtime.InteropServices.Marshal]::ReadInt32($p,32);$b=[Runtime.InteropServices.Marshal]::ReadIntPtr($p,40)
[Runtime.InteropServices.Marshal]::PtrToStringUni($b,$s/2)
'@ | Set-Content (Join-Path $home_dir "read_token.ps1") -Encoding UTF8

$approvedRepos = @{}
foreach ($slug in @("dieter-research", "calcium-explorer", "residency-study")) {
  $checkout = Join-Path (Join-Path $env:USERPROFILE "repos") $slug
  if (Test-Path (Join-Path $checkout ".git")) { $approvedRepos[$slug] = $checkout }
}
$repoJson = $approvedRepos | ConvertTo-Json -Compress

$launcher = Join-Path $home_dir "run_codex_worker.ps1"
$interactiveMode = if ($Interactive) { "1" } else { "0" }
@"
`$env:DIETER_BUILD_TOKEN = (& "$home_dir\read_token.ps1")
`$env:DIETER_LOCAL_REPOS = '$repoJson'
try { `$env:DIETER_DEVICE_TOKEN = (& "$home_dir\read_device_token.ps1") } catch { Remove-Item Env:DIETER_DEVICE_TOKEN -ErrorAction SilentlyContinue }
`$env:DIETER_CODEX_INTERACTIVE = "$interactiveMode"
& "$python" "$worker"
"@ | Set-Content $launcher -Encoding UTF8

(Get-Content (Join-Path $home_dir "read_token.ps1") -Raw).Replace("DieterBuildToken", "DieterDeviceToken") |
  Set-Content (Join-Path $home_dir "read_device_token.ps1") -Encoding UTF8

# Codex reads the bearer value from the worker process environment. The token itself never enters its config.
& codex mcp remove dieter 2>$null | Out-Null
& codex mcp add dieter --url "https://askdieter.ai/mcp" --bearer-token-env-var DIETER_DEVICE_TOKEN | Out-Null

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Days 0) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Dieter Codex worker" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Dieter Codex worker"
Write-Host "Installed. It starts when you sign in. Log: $home_dir\codex-worker.log"
