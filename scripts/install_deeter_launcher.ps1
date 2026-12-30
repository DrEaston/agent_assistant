# Install the "Deeter Workers" desktop & Start Menu icon on Windows.
# Double-clicking the icon starts your Codex worker and Ask Deeter companion and shows live status.
# Run: powershell -ExecutionPolicy Bypass -File scripts\install_deeter_launcher.ps1
param([switch]$NoAutoStart, [switch]$NoDesktop)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

$homeDir = Join-Path $env:LOCALAPPDATA "Dieter"
New-Item -ItemType Directory -Force $homeDir | Out-Null

$sourceApp = Join-Path $PSScriptRoot "deeter_workers_app.ps1"
if (-not (Test-Path $sourceApp)) {
    throw "Missing $sourceApp. Run this script from the agent_assistant repository."
}
$installedApp = Join-Path $homeDir "deeter_workers_app.ps1"
Copy-Item $sourceApp $installedApp -Force

# Generate a clean custom Deeter .ico icon locally (navy badge with emerald "D").
$iconPath = Join-Path $homeDir "deeter_workers.ico"
$size = 64
$bmp = New-Object System.Drawing.Bitmap($size, $size)
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
try {
    $gfx.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $gfx.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $gfx.Clear([System.Drawing.Color]::Transparent)

    $bgBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(20, 29, 46))
    $ringPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(34, 197, 94), 4)
    $gfx.FillEllipse($bgBrush, 3, 3, $size - 6, $size - 6)
    $gfx.DrawEllipse($ringPen, 3, 3, $size - 6, $size - 6)

    $font = New-Object System.Drawing.Font("Segoe UI", 30, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $txtBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(240, 253, 244))
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = [System.Drawing.StringAlignment]::Center
    $fmt.LineAlignment = [System.Drawing.StringAlignment]::Center
    $rect = New-Object System.Drawing.RectangleF(0, 1, $size, $size)
    $gfx.DrawString("D", $font, $txtBrush, $rect, $fmt)

    # Write a valid single-image PNG-in-ICO file (supported since Windows Vista).
    $pngStream = New-Object System.IO.MemoryStream
    $bmp.Save($pngStream, [System.Drawing.Imaging.ImageFormat]::Png)
    $pngBytes = $pngStream.ToArray()
    $pngStream.Dispose()

    $icoStream = New-Object System.IO.MemoryStream
    $bw = New-Object System.IO.BinaryWriter($icoStream)
    $bw.Write([UInt16]0)                 # reserved
    $bw.Write([UInt16]1)                 # type: icon
    $bw.Write([UInt16]1)                 # image count
    $bw.Write([Byte]$size)               # width
    $bw.Write([Byte]$size)               # height
    $bw.Write([Byte]0)                   # palette
    $bw.Write([Byte]0)                   # reserved
    $bw.Write([UInt16]1)                 # color planes
    $bw.Write([UInt16]32)                # bits per pixel
    $bw.Write([UInt32]$pngBytes.Length)  # image byte size
    $bw.Write([UInt32]22)                # offset to image data
    $bw.Write($pngBytes)
    $bw.Flush()
    [System.IO.File]::WriteAllBytes($iconPath, $icoStream.ToArray())
    $bw.Dispose()
    $icoStream.Dispose()

    $bgBrush.Dispose(); $ringPen.Dispose(); $font.Dispose(); $txtBrush.Dispose(); $fmt.Dispose()
} finally {
    $gfx.Dispose()
    $bmp.Dispose()
}

$argList = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -STA -File `"$installedApp`""
$syncPath = Join-Path $PSScriptRoot 'sync_bertha_lab.ps1'
$argList += " -LabSyncPath `"$syncPath`""
if (-not $NoAutoStart) {
    $argList += " -AutoStart"
}

function New-LauncherShortcut([string]$shortcutPath) {
    $parent = Split-Path -Parent $shortcutPath
    New-Item -ItemType Directory -Force $parent | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($shortcutPath)
    $sc.TargetPath = "powershell.exe"
    $sc.Arguments = $argList
    $sc.WorkingDirectory = $homeDir
    $sc.IconLocation = "$iconPath,0"
    $sc.Description = "Start and monitor Deeter Codex worker and Ask Deeter companion"
    $sc.Save()
}

$startMenuPath = Join-Path ([Environment]::GetFolderPath("Programs")) "Deeter Workers.lnk"
New-LauncherShortcut $startMenuPath

$desktopPath = ""
if (-not $NoDesktop) {
    $desktopDir = [Environment]::GetFolderPath("Desktop")
    if ($desktopDir) {
        $desktopPath = Join-Path $desktopDir "Deeter Workers.lnk"
        New-LauncherShortcut $desktopPath
    }
}

Write-Host "Installed Deeter Workers launcher:"
Write-Host "  App:        $installedApp"
Write-Host "  Start Menu: $startMenuPath"
if ($desktopPath) {
    Write-Host "  Desktop:    $desktopPath"
}
Write-Host "Tip: Right-click 'Deeter Workers' and choose 'Pin to taskbar' for 1-click access."
