# Sets up the Codex build worker (docs/codex_fallback_plan.md): a scheduled task that starts at sign-in.
# Asks for DIETER_BUILD_TOKEN once and keeps it in the Windows credential store (never in a file or the repo).
# Needs: Python, git, gh (signed in) and codex (signed in with ChatGPT) on this PC.
$ErrorActionPreference = "Stop"
$worker = Join-Path $PSScriptRoot "codex_build_worker.py"
$home_dir = Join-Path $env:LOCALAPPDATA "Dieter"
New-Item -ItemType Directory -Force $home_dir | Out-Null
$secret = Read-Host "Paste DIETER_BUILD_TOKEN" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret))
cmdkey /generic:DieterBuildToken /user:dieter /pass:$plain | Out-Null
# The task reads the token back from the credential store, so it never sits in the task's own settings.
$launcher = Join-Path $home_dir "run_codex_worker.ps1"
@"
`$env:DIETER_BUILD_TOKEN = (& "$home_dir\read_token.ps1")
python "$worker"
"@ | Set-Content $launcher
@'
Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class C{[DllImport("advapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)]public static extern bool CredReadW(string t,int ty,int f,out IntPtr p);}'
$p=[IntPtr]::Zero;[void][C]::CredReadW("DieterBuildToken",1,0,[ref]$p)
$s=[Runtime.InteropServices.Marshal]::ReadInt32($p,16);$b=[Runtime.InteropServices.Marshal]::ReadIntPtr($p,24)
[Runtime.InteropServices.Marshal]::PtrToStringUni($b,$s/2)
'@ | Set-Content (Join-Path $home_dir "read_token.ps1")
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$launcher`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "Dieter Codex worker" -Action $action -Trigger $trigger -Force | Out-Null
Start-ScheduledTask -TaskName "Dieter Codex worker"
Write-Host "Installed. Log: $home_dir\codex-worker.log"
