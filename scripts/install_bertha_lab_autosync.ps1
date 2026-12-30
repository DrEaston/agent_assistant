#requires -Version 5.1
# Opt in from a permanent main checkout on Bertha. Preview with -WhatIf.
[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'
$name = 'Deeter Lab - Bertha AutoSync'
$sync = Join-Path $PSScriptRoot 'sync_bertha_lab.ps1'
if (-not (Test-Path -LiteralPath $sync -PathType Leaf)) { throw 'Missing Lab sync script.' }
if (-not $PSCmdlet.ShouldProcess($name, 'Check for Lab updates every 15 minutes while signed in')) { return }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$action = New-ScheduledTaskAction -Execute (Join-Path $PSHOME 'powershell.exe') -Argument (
    '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -OnlyIfChanged' -f $sync)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings
