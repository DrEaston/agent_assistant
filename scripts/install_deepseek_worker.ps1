# Run as the Windows user who will run the task. Registration leaves it disabled.
param([string]$WorkerHome = "$env:LOCALAPPDATA\Dieter")
$ErrorActionPreference = "Stop"
$python = (Get-Command python.exe).Source
Get-Command git.exe, gh.exe | Out-Null
$names = if ($env:DIETER_OPENCODE) { $env:DIETER_OPENCODE } else { "opencode.exe", "opencode.cmd" }
$launcher = foreach ($name in $names) {
    if ([System.IO.Path]::IsPathRooted($name)) {
        Get-Item -LiteralPath $name -ErrorAction SilentlyContinue | Where-Object { -not $_.PSIsContainer } |
            Select-Object -ExpandProperty FullName
    } else {
        Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
    }
}
$launcher = $launcher | Where-Object { $_ -match '\.(exe|cmd)$' } | Select-Object -First 1
if (-not $launcher) { throw "Install opencode.exe or opencode.cmd, or set DIETER_OPENCODE to its full path." }
if (-not (Get-Command docker.exe -ErrorAction SilentlyContinue)) {
    Write-Warning "Docker is missing. Installation can continue, but builds stay idle until Docker and the approved test image are available."
}
New-Item -ItemType Directory -Force $WorkerHome | Out-Null
Copy-Item "$PSScriptRoot\deepseek_build_worker.py" $WorkerHome -Force
Copy-Item "$PSScriptRoot\check_public_files.py" $WorkerHome -Force
if (-not ("DieterCredential" -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Security;
public static class DieterCredential {
    [StructLayout(LayoutKind.Sequential)]
    struct Credential {
        public uint Flags, Type;
        public IntPtr Target, Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME Written;
        public uint Size;
        public IntPtr Blob;
    }
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern bool CredReadW(string target, int type, int flags, out IntPtr ptr);
    [DllImport("advapi32.dll")]
    static extern void CredFree(IntPtr ptr);
    public static SecureString Read(string target) {
        IntPtr ptr;
        if (!CredReadW(target, 1, 0, out ptr)) return null;
        try {
            var value = (Credential)Marshal.PtrToStructure(ptr, typeof(Credential));
            if (value.Size == 0 || value.Size % 2 != 0 || value.Blob == IntPtr.Zero) return null;
            var key = new SecureString();
            for (int i = 0; i < value.Size; i += 2) {
                char c = (char)Marshal.ReadInt16(value.Blob, i);
                if (c == 0) break;
                key.AppendChar(c);
            }
            if (key.Length > 0) return key;
            key.Dispose();
            return null;
        } finally { CredFree(ptr); }
    }
}
'@
}
$key = [DieterCredential]::Read("DieterOpenRouterKey")
try {
    if (-not $key.Length) {
        $key = Read-Host "Dedicated prepaid OpenRouter key" -AsSecureString
    }
    if (-not $key.Length) { throw "A key is required." }
    $key | ConvertFrom-SecureString | Set-Content -LiteralPath "$WorkerHome\openrouter.dpapi" -Encoding ASCII
} finally {
    if ($null -ne $key) { $key.Dispose() }
}
@'
$key = Get-Content "$PSScriptRoot\openrouter.dpapi" | ConvertTo-SecureString
try { [System.Net.NetworkCredential]::new("", $key).Password } finally { $key.Dispose() }
'@ | Set-Content "$WorkerHome\read_openrouter_key.ps1" -Encoding UTF8

# A different worker may already provide the shared build token reader.
if (-not (Test-Path -LiteralPath "$WorkerHome\read_token.ps1")) {
    $token = [DieterCredential]::Read("DieterBuildToken")
    try {
        if (-not $token.Length) {
            $token = Read-Host "Dieter build token" -AsSecureString
        }
        if (-not $token.Length) { throw "A Dieter build token is required." }
        $token | ConvertFrom-SecureString | Set-Content -LiteralPath "$WorkerHome\build_token.dpapi" -Encoding ASCII
    } finally {
        if ($null -ne $token) { $token.Dispose() }
    }
    @'
$token = Get-Content -LiteralPath "$PSScriptRoot\build_token.dpapi" | ConvertTo-SecureString
try { [System.Net.NetworkCredential]::new("", $token).Password } finally { $token.Dispose() }
'@ | Set-Content -LiteralPath "$WorkerHome\read_token.ps1" -Encoding UTF8
}

@'
$ErrorActionPreference = "Stop"
if (-not $env:DIETER_OPENCODE) { $env:DIETER_OPENCODE = Get-Content "$PSScriptRoot\deepseek-opencode.txt" }
$env:DIETER_BUILD_TOKEN = (& "$PSScriptRoot\read_token.ps1")
$env:OPENROUTER_API_KEY = (& "$PSScriptRoot\read_openrouter_key.ps1")
& (Get-Content "$PSScriptRoot\deepseek-python.txt") -I "$PSScriptRoot\deepseek_build_worker.py"
'@ | Set-Content "$WorkerHome\run_deepseek_worker.ps1" -Encoding UTF8
$python | Set-Content "$WorkerHome\deepseek-python.txt" -Encoding UTF8
$launcher | Set-Content "$WorkerHome\deepseek-opencode.txt" -Encoding UTF8
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (
    '-NoProfile -WindowStyle Hidden -File "{0}\run_deepseek_worker.ps1"' -f $WorkerHome)
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -Disable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Dieter DeepSeek worker" -User $user -RunLevel Limited -Action $action -Trigger $trigger -Settings $settings
