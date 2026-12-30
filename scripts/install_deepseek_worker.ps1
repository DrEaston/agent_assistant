# Run as the Windows user who will run the task. Registration leaves it disabled.
param([string]$WorkerHome = "$env:LOCALAPPDATA\Dieter")
$ErrorActionPreference = "Stop"
$python = (Get-Command python.exe).Source
Get-Command opencode.exe, docker.exe, git.exe, gh.exe | Out-Null
if (-not (Test-Path -LiteralPath "$WorkerHome\read_token.ps1")) {
    throw "Set up the Dieter build token helper before installing this worker."
}
Copy-Item "$PSScriptRoot\deepseek_build_worker.py" $WorkerHome -Force
Copy-Item "$PSScriptRoot\check_public_files.py" $WorkerHome -Force
$key = Read-Host "Dedicated prepaid OpenRouter key" -AsSecureString
if (-not $key.Length) { throw "A key is required." }
try {
    $key | ConvertFrom-SecureString | Set-Content "$WorkerHome\openrouter.dpapi" -Encoding ASCII
} finally {
    $key.Dispose()
}
@'
$key = Get-Content "$PSScriptRoot\openrouter.dpapi" | ConvertTo-SecureString
try { [System.Net.NetworkCredential]::new("", $key).Password } finally { $key.Dispose() }
'@ | Set-Content "$WorkerHome\read_openrouter_key.ps1" -Encoding UTF8
@'
$ErrorActionPreference = "Stop"
$env:DIETER_BUILD_TOKEN = (& "$PSScriptRoot\read_token.ps1")
$env:OPENROUTER_API_KEY = (& "$PSScriptRoot\read_openrouter_key.ps1")
& (Get-Content "$PSScriptRoot\deepseek-python.txt") -I "$PSScriptRoot\deepseek_build_worker.py"
'@ | Set-Content "$WorkerHome\run_deepseek_worker.ps1" -Encoding UTF8
$python | Set-Content "$WorkerHome\deepseek-python.txt" -Encoding UTF8
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (
    '-NoProfile -WindowStyle Hidden -File "{0}\run_deepseek_worker.ps1"' -f $WorkerHome)
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -Disable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Dieter DeepSeek worker" -User $user -RunLevel Limited -Action $action -Trigger $trigger -Settings $settings
