# Deeter Workers desktop control app for Windows (Local Workers + Live Running Lanes graphic).
# Installed by scripts\install_deeter_launcher.ps1 into %LOCALAPPDATA%\Dieter\deeter_workers_app.ps1.
param([switch]$AutoStart, [switch]$OpenLanes, [string]$LabSyncPath)
if (-not $LabSyncPath) { $LabSyncPath = Join-Path $PSScriptRoot 'sync_bertha_lab.ps1' }

$ErrorActionPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

if (-not ("DeeterBufferedPanel" -as [type])) {
    Add-Type -ReferencedAssemblies @("System.Windows.Forms", "System.Drawing") -TypeDefinition @"
using System.Windows.Forms;
public class DeeterBufferedPanel : Panel {
    public DeeterBufferedPanel() {
        this.DoubleBuffered = true;
        this.ResizeRedraw = true;
    }
}
"@
}

$dieterDir = Join-Path $env:LOCALAPPDATA "Dieter"
$iconPath = Join-Path $dieterDir "deeter_workers.ico"
$dieterUrl = if ($env:DIETER_URL) { $env:DIETER_URL.TrimEnd("/") } else { "https://askdieter.ai" }

function Get-BuildToken {
    if (-not [string]::IsNullOrWhiteSpace($env:DIETER_BUILD_TOKEN)) {
        return $env:DIETER_BUILD_TOKEN.Trim()
    }
    $reader = Join-Path $dieterDir "read_token.ps1"
    if (Test-Path $reader) {
        try {
            $tok = (& $reader 2>$null | Out-String).Trim()
            if ($tok) { return $tok }
        } catch {}
    }
    return ""
}

$workers = @(
    @{
        TaskName    = "Dieter Codex worker"
        ScriptName  = "codex_build_worker.py"
        Label       = "Codex Build Worker"
        Description = "Runs Studio Codex builds from this PC"
        Required    = $true
    },
    @{
        TaskName    = "Dieter Ask companion"
        ScriptName  = "ask_deeter_companion.py"
        Label       = "Ask Deeter Companion"
        Description = "Connects /ask and Lab GPU runs on this PC"
        Required    = $true
    },
    @{
        TaskName    = "Dieter DeepSeek worker"
        ScriptName  = "deepseek_build_worker.py"
        Label       = "DeepSeek Worker"
        Description = "Runs public Studio builds (optional)"
        Required    = $false
    },
    @{
        TaskName    = "Dieter Antigravity worker"
        ScriptName  = "antigravity_build_worker.py"
        Label       = "Antigravity Worker"
        Description = "Runs Studio Antigravity builds (optional)"
        Required    = $false
    }
)

# Use native Schedule.Service COM directly (2-5ms) instead of slow CIM/WMI cmdlets on the UI thread.
$taskFolder = $null
try {
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $taskFolder = $scheduler.GetFolder("\")
} catch {
    $taskFolder = $null
}

function Get-WorkerState([string]$taskName) {
    if ($null -ne $taskFolder) {
        try {
            $comTask = $taskFolder.GetTask($taskName)
            $stateMap = @{ 1 = "Disabled"; 2 = "Queued"; 3 = "Ready"; 4 = "Running" }
            $stateCode = [int]$comTask.State
            $state = if ($stateMap.ContainsKey($stateCode)) { $stateMap[$stateCode] } else { "Unknown" }
            $lastRun = ""
            $lrt = $comTask.LastRunTime
            if ($lrt -and $lrt.Year -gt 2000) {
                $lastRun = "Last started " + $lrt.ToString("MMM d, h:mm tt")
            }
            return @{ Installed = $true; State = $state; LastRun = $lastRun }
        } catch {
            return @{ Installed = $false; State = "NotInstalled"; LastRun = "Not installed on this PC" }
        }
    }
    try {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
        $info = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction SilentlyContinue
        $state = [string]$task.State
        $lastRun = ""
        if ($info -and $info.LastRunTime -and $info.LastRunTime.Year -gt 2000) {
            $lastRun = "Last started " + $info.LastRunTime.ToString("MMM d, h:mm tt")
        }
        return @{ Installed = $true; State = $state; LastRun = $lastRun }
    } catch {
        return @{ Installed = $false; State = "NotInstalled"; LastRun = "Not installed on this PC" }
    }
}

function Start-WorkerTask([string]$taskName) {
    if ($null -ne $taskFolder) {
        try {
            $comTask = $taskFolder.GetTask($taskName)
            if ([int]$comTask.State -ne 4) {
                $null = $comTask.Run($null)
            }
            return $true
        } catch {
            return $false
        }
    }
    $st = Get-WorkerState $taskName
    if (-not $st.Installed) { return $false }
    if ($st.State -ne "Running") {
        Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    }
    return $true
}

function Stop-WorkerProcesses([string]$taskName) {
    $worker = $workers | Where-Object { $_.TaskName -eq $taskName } | Select-Object -First 1
    if (-not $worker -or -not $worker.ScriptName) { return }
    $scriptName = $worker.ScriptName
    try {
        Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -and $_.CommandLine.Contains($scriptName) -and $_.ProcessId -ne $PID } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    } catch {}
}

function Stop-WorkerTask([string]$taskName) {
    if ($null -ne $taskFolder) {
        try {
            $comTask = $taskFolder.GetTask($taskName)
            $comTask.Stop(0)
            Stop-WorkerProcesses $taskName
            return $true
        } catch {
            Stop-WorkerProcesses $taskName
            return $false
        }
    }
    $st = Get-WorkerState $taskName
    if (-not $st.Installed) { return $false }
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Stop-WorkerProcesses $taskName
    return $true
}

# Only display optional workers if they are actually installed.
$visibleWorkers = @()
foreach ($w in $workers) {
    $st = Get-WorkerState $w.TaskName
    if ($w.Required -or $st.Installed) {
        $visibleWorkers += $w
    }
}

$bgDark   = [System.Drawing.Color]::FromArgb(20, 24, 32)
$cardBg   = [System.Drawing.Color]::FromArgb(30, 36, 48)
$cardEdge = [System.Drawing.Color]::FromArgb(46, 56, 74)
$textMain = [System.Drawing.Color]::FromArgb(238, 242, 248)
$textMute = [System.Drawing.Color]::FromArgb(155, 166, 184)
$tabIdle  = [System.Drawing.Color]::FromArgb(26, 31, 42)
$tabOn    = [System.Drawing.Color]::FromArgb(36, 44, 60)

$formWidth = 544
$formHeight = 548

$form = New-Object System.Windows.Forms.Form
$form.Text = "Deeter Workers"
$form.ClientSize = New-Object System.Drawing.Size($formWidth, $formHeight)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
$form.MaximizeBox = $false
$form.BackColor = $bgDark
$form.ForeColor = $textMain
$form.Font = New-Object System.Drawing.Font("Segoe UI", 9.5)
if (Test-Path $iconPath) {
    try { $form.Icon = New-Object System.Drawing.Icon($iconPath) } catch {}
}

$title = New-Object System.Windows.Forms.Label
$title.Text = "Deeter Workers"
$title.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 14)
$title.Location = New-Object System.Drawing.Point(20, 12)
$title.Size = New-Object System.Drawing.Size(300, 28)
$form.Controls.Add($title)

$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = "Local PC workers and live build + GPU training lanes across Deeter."
$subtitle.ForeColor = $textMute
$subtitle.Location = New-Object System.Drawing.Point(20, 40)
$subtitle.Size = New-Object System.Drawing.Size(500, 20)
$form.Controls.Add($subtitle)

# Custom dark-mode tab bar (avoids bright white WinForms TabControl chrome in dark mode).
$tabBar = New-Object System.Windows.Forms.Panel
$tabBar.Location = New-Object System.Drawing.Point(20, 66)
$tabBar.Size = New-Object System.Drawing.Size(504, 34)
$tabBar.BackColor = $bgDark
$form.Controls.Add($tabBar)

$tabWorkersBtn = New-Object System.Windows.Forms.Button
$tabWorkersBtn.Text = "Local Workers"
$tabWorkersBtn.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
$tabWorkersBtn.FlatAppearance.BorderSize = 0
$tabWorkersBtn.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 9.5)
$tabWorkersBtn.Location = New-Object System.Drawing.Point(0, 0)
$tabWorkersBtn.Size = New-Object System.Drawing.Size(140, 31)
$tabBar.Controls.Add($tabWorkersBtn)

$tabLanesBtn = New-Object System.Windows.Forms.Button
$tabLanesBtn.Text = "Running Lanes"
$tabLanesBtn.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
$tabLanesBtn.FlatAppearance.BorderSize = 0
$tabLanesBtn.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 9.5)
$tabLanesBtn.Location = New-Object System.Drawing.Point(148, 0)
$tabLanesBtn.Size = New-Object System.Drawing.Size(150, 31)
$tabBar.Controls.Add($tabLanesBtn)

$tabUnderline = New-Object System.Windows.Forms.Panel
$tabUnderline.BackColor = [System.Drawing.Color]::FromArgb(56, 189, 248)
$tabUnderline.Size = New-Object System.Drawing.Size(140, 3)
$tabUnderline.Location = New-Object System.Drawing.Point(0, 31)
$tabBar.Controls.Add($tabUnderline)

$tabDivider = New-Object System.Windows.Forms.Panel
$tabDivider.BackColor = $cardEdge
$tabDivider.Location = New-Object System.Drawing.Point(20, 101)
$tabDivider.Size = New-Object System.Drawing.Size(504, 1)
$form.Controls.Add($tabDivider)

# ---------------- Tab 1: Local Workers ----------------

$workersPanel = New-Object System.Windows.Forms.Panel
$workersPanel.Location = New-Object System.Drawing.Point(0, 108)
$workersPanel.Size = New-Object System.Drawing.Size($formWidth, ($formHeight - 116))
$workersPanel.BackColor = $bgDark
$form.Controls.Add($workersPanel)

$rows = @()
$y = 8
$rowHeight = 72
foreach ($w in $visibleWorkers) {
    $card = New-Object System.Windows.Forms.Panel
    $card.Location = New-Object System.Drawing.Point(20, $y)
    $card.Size = New-Object System.Drawing.Size(504, 62)
    $card.BackColor = $cardBg
    $workersPanel.Controls.Add($card)

    $dot = New-Object System.Windows.Forms.Label
    $dot.Text = [char]0x25CF
    $dot.Font = New-Object System.Drawing.Font("Segoe UI", 13)
    $dot.Location = New-Object System.Drawing.Point(12, 16)
    $dot.Size = New-Object System.Drawing.Size(22, 26)
    $card.Controls.Add($dot)

    $nameLbl = New-Object System.Windows.Forms.Label
    $nameLbl.Text = $w.Label
    $nameLbl.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 10)
    $nameLbl.Location = New-Object System.Drawing.Point(36, 8)
    $nameLbl.Size = New-Object System.Drawing.Size(260, 20)
    $card.Controls.Add($nameLbl)

    $metaLbl = New-Object System.Windows.Forms.Label
    $metaLbl.Text = $w.Description
    $metaLbl.Font = New-Object System.Drawing.Font("Segoe UI", 8.5)
    $metaLbl.ForeColor = $textMute
    $metaLbl.Location = New-Object System.Drawing.Point(36, 30)
    $metaLbl.Size = New-Object System.Drawing.Size(280, 22)
    $card.Controls.Add($metaLbl)

    $badge = New-Object System.Windows.Forms.Label
    $badge.Text = "..."
    $badge.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 8.5)
    $badge.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight
    $badge.Location = New-Object System.Drawing.Point(324, 18)
    $badge.Size = New-Object System.Drawing.Size(84, 24)
    $card.Controls.Add($badge)

    $toggleBtn = New-Object System.Windows.Forms.Button
    $toggleBtn.Text = "Start"
    $toggleBtn.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $toggleBtn.FlatAppearance.BorderSize = 0
    $toggleBtn.BackColor = [System.Drawing.Color]::FromArgb(49, 60, 78)
    $toggleBtn.ForeColor = [System.Drawing.Color]::White
    $toggleBtn.Location = New-Object System.Drawing.Point(416, 16)
    $toggleBtn.Size = New-Object System.Drawing.Size(76, 30)
    $toggleBtn.Tag = $w.TaskName
    $card.Controls.Add($toggleBtn)

    $rows += @{
        Worker = $w
        Dot    = $dot
        Meta   = $metaLbl
        Badge  = $badge
        Button = $toggleBtn
    }
    $y += $rowHeight
}

$statusLine = New-Object System.Windows.Forms.Label
$statusLine.Text = ""
$statusLine.Font = New-Object System.Drawing.Font("Segoe UI", 8.5)
$statusLine.ForeColor = $textMute
$statusLine.Location = New-Object System.Drawing.Point(20, ($y + 4))
$statusLine.Size = New-Object System.Drawing.Size(504, 20)
$workersPanel.Controls.Add($statusLine)

$btnY = $y + 30

function New-ActionButton([System.Windows.Forms.Control]$parent, [string]$text, [int]$x, [int]$by, [int]$width, [System.Drawing.Color]$bg) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text
    $b.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $b.FlatAppearance.BorderSize = 0
    $b.BackColor = $bg
    $b.ForeColor = [System.Drawing.Color]::White
    $b.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 9.2)
    $b.Location = New-Object System.Drawing.Point($x, $by)
    $b.Size = New-Object System.Drawing.Size($width, 34)
    $parent.Controls.Add($b)
    return $b
}

$startAllBtn   = New-ActionButton $workersPanel "Start All"   20  $btnY 90  ([System.Drawing.Color]::FromArgb(22, 163, 74))
$restartAllBtn = New-ActionButton $workersPanel "Restart All" 118 $btnY 100 ([System.Drawing.Color]::FromArgb(37, 99, 235))
$stopAllBtn    = New-ActionButton $workersPanel "Stop All"    226 $btnY 84  ([System.Drawing.Color]::FromArgb(185, 28, 28))
$updateLabBtn  = New-ActionButton $workersPanel "Update Lab"  318 $btnY 104 ([System.Drawing.Color]::FromArgb(15, 118, 110))
$openSiteBtn   = New-ActionButton $workersPanel "Open Site"   430 $btnY 94  ([System.Drawing.Color]::FromArgb(51, 65, 85))

$labTimer = New-Object System.Windows.Forms.Timer
$labTimer.Interval = 500
$labResultUntil = [DateTime]::MinValue
$updateLabBtn.Add_Click({
    $script:labResultUntil = (Get-Date).AddSeconds(20)
    if (-not (Test-Path -LiteralPath $LabSyncPath -PathType Leaf)) {
        $statusLine.Text = "Lab sync script missing. Reinstall the launcher from main."
        return
    }
    try {
        $info = New-Object System.Diagnostics.ProcessStartInfo
        $info.FileName = Join-Path $PSHOME 'powershell.exe'
        $info.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}"' -f $LabSyncPath
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardError = $true
        $script:labProcess = [Diagnostics.Process]::Start($info)
        $script:labErrors = $labProcess.StandardError.ReadToEndAsync()
        $updateLabBtn.Enabled = $false
        $statusLine.Text = "Checking for an idle Lab and updating..."
        $labTimer.Start()
    } catch {
        $statusLine.Text = "Could not start the Lab update."
    }
})
$labTimer.Add_Tick({
    if (-not $labProcess.HasExited -or -not $labErrors.IsCompleted) { return }
    $labTimer.Stop()
    $statusLine.Text = if ($labProcess.ExitCode -eq 0) {
        "Lab updated. Companion started."
    } elseif ($labErrors.Result -match 'unfinished run|Lab process is running|update is already running') {
        "Lab is busy. Try again when idle."
    } else {
        "Lab update failed. Check the main checkout and Bertha companion task."
    }
    $script:labResultUntil = (Get-Date).AddSeconds(20)
    $labProcess.Dispose()
    $updateLabBtn.Enabled = $true
})

$logsLink = New-Object System.Windows.Forms.LinkLabel
$logsLink.Text = "Open logs folder"
$logsLink.LinkColor = [System.Drawing.Color]::FromArgb(125, 211, 252)
$logsLink.Location = New-Object System.Drawing.Point(20, ($btnY + 44))
$logsLink.Size = New-Object System.Drawing.Size(140, 20)
$logsLink.Add_LinkClicked({
    if (Test-Path $dieterDir) { Start-Process explorer.exe $dieterDir }
})
$workersPanel.Controls.Add($logsLink)

# ---------------- Tab 2: Running Lanes Graphic ----------------

$lanesPanel = New-Object System.Windows.Forms.Panel
$lanesPanel.Location = New-Object System.Drawing.Point(0, 108)
$lanesPanel.Size = New-Object System.Drawing.Size($formWidth, ($formHeight - 116))
$lanesPanel.BackColor = $bgDark
$lanesPanel.Visible = $false
$form.Controls.Add($lanesPanel)

$lanesCanvas = New-Object DeeterBufferedPanel
$lanesCanvas.Location = New-Object System.Drawing.Point(16, 4)
$lanesCanvas.Size = New-Object System.Drawing.Size(512, 388)
$lanesCanvas.BackColor = $bgDark
$lanesPanel.Controls.Add($lanesCanvas)

$lanesBtnY = 398
$refreshLanesBtn = New-ActionButton $lanesPanel "Refresh"     20  $lanesBtnY 96  ([System.Drawing.Color]::FromArgb(37, 99, 235))
$studioNowBtn    = New-ActionButton $lanesPanel "Studio Now"  124 $lanesBtnY 112 ([System.Drawing.Color]::FromArgb(51, 65, 85))
$openLabBtn      = New-ActionButton $lanesPanel "Deeter Lab"  244 $lanesBtnY 108 ([System.Drawing.Color]::FromArgb(15, 118, 110))

$lanesMetaLbl = New-Object System.Windows.Forms.Label
$lanesMetaLbl.Text = "Click Refresh to load live lanes"
$lanesMetaLbl.Font = New-Object System.Drawing.Font("Segoe UI", 8.5)
$lanesMetaLbl.ForeColor = $textMute
$lanesMetaLbl.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight
$lanesMetaLbl.Location = New-Object System.Drawing.Point(356, ($lanesBtnY + 6))
$lanesMetaLbl.Size = New-Object System.Drawing.Size(168, 22)
$lanesPanel.Controls.Add($lanesMetaLbl)

$script:lanesData = $null
$script:lanesError = ""
$script:lanesUpdated = ""
$script:lanesFetching = $false
$script:activeTab = "workers"

function New-RoundedRectPath([float]$x, [float]$y, [float]$w, [float]$h, [float]$r) {
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $r * 2
    if ($d -gt $w) { $d = $w }
    if ($d -gt $h) { $d = $h }
    $path.AddArc($x, $y, $d, $d, 180, 90)
    $path.AddArc($x + $w - $d, $y, $d, $d, 270, 90)
    $path.AddArc($x + $w - $d, $y + $h - $d, $d, $d, 0, 90)
    $path.AddArc($x, $y + $h - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    return $path
}

function Clip-Text([string]$s, [int]$maxLen) {
    if (-not $s) { return "" }
    $clean = ($s -replace "\s+", " ").Trim()
    if ($clean.Length -le $maxLen) { return $clean }
    return $clean.Substring(0, [Math]::Max(1, $maxLen - 1)) + [char]0x2026
}

$lanesCanvas.Add_Paint({
    param($sender, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit
    $g.Clear($bgDark)

    $fontTitle  = New-Object System.Drawing.Font("Segoe UI Semibold", 9.5)
    $fontSmall  = New-Object System.Drawing.Font("Segoe UI", 8.2)
    $fontTiny   = New-Object System.Drawing.Font("Segoe UI Semibold", 7.8)
    $brushMain  = New-Object System.Drawing.SolidBrush($textMain)
    $brushMute  = New-Object System.Drawing.SolidBrush($textMute)
    $brushCard  = New-Object System.Drawing.SolidBrush($cardBg)
    $penBorder  = New-Object System.Drawing.Pen($cardEdge, 1)
    $brushGreen = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(34, 197, 94))
    $brushAmber = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245, 158, 11))
    $brushDim   = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(64, 76, 98))
    $brushPill  = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(22, 27, 37))

    try {
        $data = $script:lanesData
        $lanesList = @()
        $machinesList = @()
        $queuedList = @()
        $labObj = $null
        if ($null -ne $data) {
            if ($data.lanes) { $lanesList = @($data.lanes) }
            if ($data.machines) { $machinesList = @($data.machines) }
            if ($data.queued) { $queuedList = @($data.queued) }
            $labObj = $data.lab
        }

        # Fallback snapshot from local PC workers when offline / waiting on first fetch.
        if ($lanesList.Count -eq 0) {
            $codexRunning = ((Get-WorkerState "Dieter Codex worker").State -eq "Running")
            $agyRunning   = ((Get-WorkerState "Dieter Antigravity worker").State -eq "Running")
            $labRunning   = ((Get-WorkerState "Dieter Ask companion").State -eq "Running")
            $lanesList = @(
                [PSCustomObject]@{ key = "codex"; label = "Codex"; slots_total = 2; slots_busy = $(if ($codexRunning) { 1 } else { 0 }); paused = $false; status = $(if ($codexRunning) { "idle" } else { "idle" }); active = @() },
                [PSCustomObject]@{ key = "claude"; label = "Claude"; slots_total = 1; slots_busy = 0; paused = $false; status = "idle"; active = @() },
                [PSCustomObject]@{ key = "deepseek"; label = "DeepSeek"; slots_total = 1; slots_busy = 0; paused = $false; status = "idle"; active = @() },
                [PSCustomObject]@{ key = "antigravity"; label = "Antigravity"; slots_total = 2; slots_busy = 0; paused = $false; status = $(if ($agyRunning) { "idle" } else { "idle" }); active = @() },
                [PSCustomObject]@{ key = "claude_duet"; label = "Claude Duet"; slots_total = 1; slots_busy = 0; paused = $false; status = "idle"; active = @() }
            )
            $labObj = [PSCustomObject]@{ paired = $labRunning; companion_version = 0; busy = $false; active_recipe = ""; active_stage = ""; progress = 0; queue_count = 0; last_completed = "" }
        }

        # 1. Summary KPI strip
        $activeTotal = 0
        $slotTotal = 0
        foreach ($ln in $lanesList) {
            $activeTotal += [int]$ln.slots_busy
            $slotTotal   += [int]$ln.slots_total
        }
        $queuedTotal = $queuedList.Count
        $gpuBusy = ($null -ne $labObj -and [bool]$labObj.busy)

        $kpis = @(
            @{ Label = "RUNNING"; Value = "$activeTotal / $slotTotal slots"; Color = $(if ($activeTotal -gt 0) { [System.Drawing.Color]::FromArgb(34, 197, 94) } else { [System.Drawing.Color]::FromArgb(148, 163, 184) }) },
            @{ Label = "QUEUED";  Value = "$queuedTotal waiting"; Color = $(if ($queuedTotal -gt 0) { [System.Drawing.Color]::FromArgb(245, 158, 11) } else { [System.Drawing.Color]::FromArgb(148, 163, 184) }) },
            @{ Label = "LAB GPU"; Value = $(if ($gpuBusy) { "Training" } elseif ($null -ne $labObj -and $labObj.paired) { "Ready" } else { "Offline" }); Color = $(if ($gpuBusy) { [System.Drawing.Color]::FromArgb(34, 197, 94) } elseif ($null -ne $labObj -and $labObj.paired) { [System.Drawing.Color]::FromArgb(56, 189, 248) } else { [System.Drawing.Color]::FromArgb(148, 163, 184) }) }
        )
        $kx = 4
        foreach ($kpi in $kpis) {
            $kp = New-RoundedRectPath $kx 4 162 38 7
            $g.FillPath($brushCard, $kp)
            $g.DrawPath($penBorder, $kp)
            $kp.Dispose()
            $kBrush = New-Object System.Drawing.SolidBrush($kpi.Color)
            $g.FillEllipse($kBrush, ($kx + 10), 17, 10, 10)
            $g.DrawString($kpi.Label, $fontTiny, $brushMute, ($kx + 26), 8)
            $g.DrawString($kpi.Value, $fontTitle, $brushMain, ($kx + 26), 20)
            $kBrush.Dispose()
            $kx += 170
        }

        # 2. Four Build Lane cards with visual slot meters and active build/machine pills
        $accentMap = @{
            "codex"       = [System.Drawing.Color]::FromArgb(56, 189, 248)
            "claude"      = [System.Drawing.Color]::FromArgb(129, 140, 248)
            "deepseek" = [System.Drawing.Color]::FromArgb(85, 140, 245)
            "antigravity" = [System.Drawing.Color]::FromArgb(45, 212, 191)
            "claude_duet" = [System.Drawing.Color]::FromArgb(192, 132, 252)
        }

        $ly = 50
        foreach ($ln in $lanesList) {
            $key = [string]$ln.key
            $accent = if ($accentMap.ContainsKey($key)) { $accentMap[$key] } else { [System.Drawing.Color]::FromArgb(148, 163, 184) }
            $cardH = if ($key -eq "codex" -and $machinesList.Count -gt 0) { 64 } else { 48 }
            $cp = New-RoundedRectPath 4 $ly 502 $cardH 8
            $g.FillPath($brushCard, $cp)
            $g.DrawPath($penBorder, $cp)
            $cp.Dispose()

            # Left accent bar
            $accBrush = New-Object System.Drawing.SolidBrush($accent)
            $ap = New-RoundedRectPath 4 $ly 5 $cardH 3
            $g.FillPath($accBrush, $ap)
            $ap.Dispose()

            # Status LED + Lane Name
            $st = [string]$ln.status
            $ledBrush = if ($st -eq "running") { $brushGreen } elseif ($st -eq "paused") { $brushAmber } else { $brushDim }
            $g.FillEllipse($ledBrush, 18, ($ly + 11), 9, 9)
            $g.DrawString([string]$ln.label, $fontTitle, $brushMain, 33, ($ly + 6))

            # Segmented slot meter (visual slot pills)
            $slotsN = [Math]::Max(1, [Math]::Min(6, [int]$ln.slots_total))
            $busyN  = [Math]::Max(0, [Math]::Min($slotsN, [int]$ln.slots_busy))
            $segW = 24
            $segGap = 5
            $meterStartX = 418 - ($slotsN * ($segW + $segGap))
            for ($si = 0; $si -lt $slotsN; $si++) {
                $sx = $meterStartX + ($si * ($segW + $segGap))
                $sp = New-RoundedRectPath $sx ($ly + 10) $segW 10 4
                if ($si -lt $busyN) {
                    $g.FillPath($accBrush, $sp)
                } elseif ($st -eq "paused") {
                    $g.FillPath($brushAmber, $sp)
                } else {
                    $g.FillPath($brushDim, $sp)
                }
                $sp.Dispose()
            }

            # Right status badge
            $badgeText = if ($st -eq "running") { "RUNNING" } elseif ($st -eq "paused") { "PAUSED" } else { "IDLE" }
            $badgeColor = if ($st -eq "running") { [System.Drawing.Color]::FromArgb(74, 222, 128) } elseif ($st -eq "paused") { [System.Drawing.Color]::FromArgb(251, 191, 36) } else { $textMute }
            $badgeBrush = New-Object System.Drawing.SolidBrush($badgeColor)
            $g.DrawString($badgeText, $fontTiny, $badgeBrush, 434, ($ly + 9))
            $badgeBrush.Dispose()

            # Detail line: active build or idle summary
            $activeItems = @($ln.active)
            if ($activeItems.Count -gt 0) {
                $first = $activeItems[0]
                $rep = if ($first.report_id) { "#$($first.report_id) " } else { "" }
                $wrk = if ($first.worker) { " [$($first.worker)]" } else { "" }
                $mins = if ($null -ne $first.elapsed_min) { " · $($first.elapsed_min)m" } else { "" }
                $extra = if ($activeItems.Count -gt 1) { " (+$($activeItems.Count - 1) more)" } else { "" }
                $detail = Clip-Text ($rep + [string]$first.title + $wrk + $mins + $extra) 74
                $g.DrawString($detail, $fontSmall, $brushMain, 18, ($ly + 26))
            } else {
                $idleText = if ($st -eq "paused") { "Paused — not claiming queued builds" } else { "Idle — $slotsN slot$(if ($slotsN -ne 1) {'s'}) ready" }
                $g.DrawString($idleText, $fontSmall, $brushMute, 18, ($ly + 26))
            }

            # Machine slot mini-pills inside Codex card
            if ($key -eq "codex" -and $machinesList.Count -gt 0) {
                $mx = 18
                foreach ($m in $machinesList) {
                    $mSlots = @($m.slots)
                    $mBusy = @($mSlots | Where-Object { $null -ne $_.build_id }).Count
                    $mCap = [Math]::Max(1, [int]$m.capacity)
                    $pillText = "$($m.machine): $mBusy/$mCap"
                    $pillW = [Math]::Max(104, ($pillText.Length * 7) + 22)
                    if (($mx + $pillW) -gt 494) { break }
                    $mp = New-RoundedRectPath $mx ($ly + 43) $pillW 16 6
                    $g.FillPath($brushPill, $mp)
                    $mp.Dispose()
                    $mDot = if ($mBusy -gt 0) { $brushGreen } else { $brushDim }
                    $g.FillEllipse($mDot, ($mx + 6), ($ly + 47), 7, 7)
                    $g.DrawString($pillText, $fontTiny, $brushMute, ($mx + 16), ($ly + 45))
                    $mx += $pillW + 8
                }
            }

            $accBrush.Dispose()
            $ly += $cardH + 6
        }

        # 3. Deeter Lab / GPU Training Lane card
        $labH = 54
        $lp = New-RoundedRectPath 4 $ly 502 $labH 8
        $g.FillPath($brushCard, $lp)
        $g.DrawPath($penBorder, $lp)
        $lp.Dispose()

        $gpuAccent = if ($gpuBusy) { [System.Drawing.Color]::FromArgb(34, 197, 94) } else { [System.Drawing.Color]::FromArgb(245, 158, 11) }
        $gpuBrush = New-Object System.Drawing.SolidBrush($gpuAccent)
        $gp = New-RoundedRectPath 4 $ly 5 $labH 3
        $g.FillPath($gpuBrush, $gp)
        $gp.Dispose()

        $g.FillEllipse($(if ($gpuBusy) { $brushGreen } elseif ($null -ne $labObj -and $labObj.paired) { $gpuBrush } else { $brushDim }), 18, ($ly + 11), 9, 9)
        $verTag = if ($null -ne $labObj -and [int]$labObj.companion_version -gt 0) { " (v$($labObj.companion_version))" } else { "" }
        $g.DrawString("Deeter Lab · GPU$verTag", $fontTitle, $brushMain, 33, ($ly + 6))

        if ($gpuBusy) {
            $pct = [Math]::Max(0, [Math]::Min(100, [int]$labObj.progress))
            $barBg = New-RoundedRectPath 250 ($ly + 10) 168 10 4
            $g.FillPath($brushDim, $barBg)
            $barBg.Dispose()
            if ($pct -gt 0) {
                $fillW = [Math]::Max(8, [int](168 * $pct / 100))
                $barFg = New-RoundedRectPath 250 ($ly + 10) $fillW 10 4
                $g.FillPath($brushGreen, $barFg)
                $barFg.Dispose()
            }
            $g.DrawString("$pct%", $fontTiny, $brushGreen, 434, ($ly + 9))
            $stage = if ($labObj.active_stage) { " · $($labObj.active_stage)" } else { "" }
            $g.DrawString((Clip-Text "Running: $($labObj.active_recipe)$stage" 74), $fontSmall, $brushMain, 18, ($ly + 29))
        } else {
            $qCnt = if ($null -ne $labObj) { [int]$labObj.queue_count } else { 0 }
            $lastDone = if ($null -ne $labObj -and $labObj.last_completed) { " · Last: $($labObj.last_completed)" } else { "" }
            $labBadge = if ($null -ne $labObj -and $labObj.paired) { "READY" } else { "OFFLINE" }
            $g.DrawString($labBadge, $fontTiny, $brushMute, 434, ($ly + 9))
            $g.DrawString((Clip-Text "GPU idle · Queue: $qCnt$lastDone" 74), $fontSmall, $brushMute, 18, ($ly + 29))
        }
        $gpuBrush.Dispose()
        $ly += $labH + 6

        # 4. Queue / Blocker strip
        $footH = 38
        $fp = New-RoundedRectPath 4 $ly 502 $footH 7
        $g.FillPath($brushPill, $fp)
        $g.DrawPath($penBorder, $fp)
        $fp.Dispose()

        $idleNote = ""
        foreach ($m in $machinesList) {
            foreach ($s in @($m.slots)) {
                if ($s.idle_reason -and $s.idle_reason -ne "no eligible work is queued") {
                    $idleNote = [string]$s.idle_reason
                    break
                }
            }
            if ($idleNote) { break }
        }

        if ($script:lanesError) {
            $g.DrawString((Clip-Text $script:lanesError 76), $fontSmall, $brushAmber, 14, ($ly + 11))
        } elseif ($queuedList.Count -gt 0) {
            $qNames = @()
            foreach ($q in $queuedList) {
                $qNames += if ($q.report_id) { "#$($q.report_id)" } else { "build #$($q.build_id)" }
            }
            $qLine = "Queued: " + ($qNames -join ", ")
            if ($idleNote) { $qLine += " · " + $idleNote }
            $g.DrawString((Clip-Text $qLine 76), $fontSmall, $brushAmber, 14, ($ly + 11))
        } elseif ($null -eq $data) {
            $g.DrawString("Fetching live lanes from $dieterUrl...", $fontSmall, $brushMute, 14, ($ly + 11))
        } else {
            $g.DrawString("Queue clear — all idle slots are ready to claim new work.", $fontSmall, $brushMute, 14, ($ly + 11))
        }
    } finally {
        $fontTitle.Dispose(); $fontSmall.Dispose(); $fontTiny.Dispose()
        $brushMain.Dispose(); $brushMute.Dispose(); $brushCard.Dispose()
        $penBorder.Dispose(); $brushGreen.Dispose(); $brushAmber.Dispose()
        $brushDim.Dispose(); $brushPill.Dispose()
    }
})

function Update-LanesAsync {
    if ($script:lanesFetching -or $form.IsDisposed) { return }
    $token = Get-BuildToken
    if (-not $token) {
        $script:lanesError = "No DIETER_BUILD_TOKEN found — showing local workers only."
        $lanesMetaLbl.Text = "Local only"
        $lanesCanvas.Invalidate()
        return
    }
    $script:lanesFetching = $true
    $lanesMetaLbl.Text = "Refreshing..."
    $wc = New-Object System.Net.WebClient
    $wc.Encoding = [System.Text.Encoding]::UTF8
    $wc.Headers.Add("X-Dieter-Build", $token)
    $wc.Add_DownloadStringCompleted({
        param($sender, $ev)
        $script:lanesFetching = $false
        try {
            if ($form.IsDisposed) { return }
            if ($ev.Error) {
                $script:lanesError = "Offline or unreachable — showing last known lanes."
                $lanesMetaLbl.Text = "Offline"
            } else {
                $parsed = $ev.Result | ConvertFrom-Json
                $script:lanesData = $parsed
                $script:lanesError = ""
                $script:lanesUpdated = (Get-Date).ToString("h:mm:ss tt")
                $lanesMetaLbl.Text = "Updated " + $script:lanesUpdated
            }
            $lanesCanvas.Invalidate()
        } catch {
            $script:lanesError = "Could not read lane status."
            $lanesMetaLbl.Text = "Parse error"
            $lanesCanvas.Invalidate()
        } finally {
            $sender.Dispose()
        }
    })
    try {
        $wc.DownloadStringAsync([Uri]"$dieterUrl/chat/api/runners/status")
    } catch {
        $script:lanesFetching = $false
        $script:lanesError = "Could not connect to $dieterUrl."
        $lanesMetaLbl.Text = "Offline"
        $wc.Dispose()
        $lanesCanvas.Invalidate()
    }
}

function Set-ActiveTab([string]$name) {
    $script:activeTab = $name
    $isWorkers = ($name -eq "workers")
    $workersPanel.Visible = $isWorkers
    $lanesPanel.Visible = (-not $isWorkers)
    $tabWorkersBtn.BackColor = if ($isWorkers) { $tabOn } else { $tabIdle }
    $tabWorkersBtn.ForeColor = if ($isWorkers) { $textMain } else { $textMute }
    $tabLanesBtn.BackColor = if (-not $isWorkers) { $tabOn } else { $tabIdle }
    $tabLanesBtn.ForeColor = if (-not $isWorkers) { $textMain } else { $textMute }
    if ($isWorkers) {
        $tabUnderline.Location = New-Object System.Drawing.Point(0, 31)
        $tabUnderline.Size = New-Object System.Drawing.Size(140, 3)
    } else {
        $tabUnderline.Location = New-Object System.Drawing.Point(148, 31)
        $tabUnderline.Size = New-Object System.Drawing.Size(150, 3)
        $lanesCanvas.Invalidate()
        Update-LanesAsync
    }
}

$tabWorkersBtn.Add_Click({ Set-ActiveTab "workers" })
$tabLanesBtn.Add_Click({ Set-ActiveTab "lanes" })

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 5000

$lanesTimer = New-Object System.Windows.Forms.Timer
$lanesTimer.Interval = 10000

$delayedRefresh = New-Object System.Windows.Forms.Timer
$delayedRefresh.Interval = 450

$restartTimer = New-Object System.Windows.Forms.Timer
$restartTimer.Interval = 600

$refreshStatus = {
    $timer.Stop()
    try {
        $runningCount = 0
        $installedCount = 0
        foreach ($r in $rows) {
            $st = Get-WorkerState $r.Worker.TaskName
            if (-not $st.Installed) {
                $r.Dot.ForeColor = [System.Drawing.Color]::FromArgb(100, 116, 139)
                $r.Badge.Text = "Not set up"
                $r.Badge.ForeColor = [System.Drawing.Color]::FromArgb(148, 163, 184)
                $r.Meta.Text = "Run installer script first"
                $r.Button.Text = "Missing"
                $r.Button.Enabled = $false
            } elseif ($st.State -eq "Running") {
                $installedCount++
                $runningCount++
                $r.Dot.ForeColor = [System.Drawing.Color]::FromArgb(34, 197, 94)
                $r.Badge.Text = "Running"
                $r.Badge.ForeColor = [System.Drawing.Color]::FromArgb(74, 222, 128)
                $r.Meta.Text = if ($st.LastRun) { $st.LastRun } else { $r.Worker.Description }
                $r.Button.Text = "Stop"
                $r.Button.Enabled = $true
            } else {
                $installedCount++
                $r.Dot.ForeColor = [System.Drawing.Color]::FromArgb(245, 158, 11)
                $r.Badge.Text = "Stopped"
                $r.Badge.ForeColor = [System.Drawing.Color]::FromArgb(251, 191, 36)
                $r.Meta.Text = if ($st.LastRun) { $st.LastRun } else { $r.Worker.Description }
                $r.Button.Text = "Start"
                $r.Button.Enabled = $true
            }
        }
        if ($labTimer.Enabled -or (Get-Date) -lt $labResultUntil) { return }
        if ($installedCount -eq 0) {
            $statusLine.Text = "No worker tasks installed yet."
        } elseif ($runningCount -eq $installedCount) {
            $statusLine.Text = "All $runningCount workers are running."
        } else {
            $statusLine.Text = "$runningCount of $installedCount workers running."
        }
    } finally {
        if (-not $form.IsDisposed) { $timer.Start() }
    }
}

$scheduleRefresh = {
    $delayedRefresh.Stop()
    $delayedRefresh.Start()
}

$timer.Add_Tick($refreshStatus)
$lanesTimer.Add_Tick({
    if ($script:activeTab -eq "lanes") { Update-LanesAsync }
})
$delayedRefresh.Add_Tick({
    $delayedRefresh.Stop()
    & $refreshStatus
})
$restartTimer.Add_Tick({
    $restartTimer.Stop()
    foreach ($r in $rows) { Start-WorkerTask $r.Worker.TaskName | Out-Null }
    $statusLine.Text = "Restarted all workers."
    & $scheduleRefresh
})

foreach ($r in $rows) {
    $btn = $r.Button
    $btn.Add_Click({
        param($sender, $e)
        $taskName = [string]$sender.Tag
        $st = Get-WorkerState $taskName
        if ($st.State -eq "Running") {
            Stop-WorkerTask $taskName | Out-Null
            $statusLine.Text = "Stopped $taskName."
        } else {
            Start-WorkerTask $taskName | Out-Null
            $statusLine.Text = "Starting $taskName..."
        }
        & $scheduleRefresh
    })
}

$startAllBtn.Add_Click({
    $started = 0
    foreach ($r in $rows) {
        if (Start-WorkerTask $r.Worker.TaskName) { $started++ }
    }
    $statusLine.Text = if ($started -gt 0) { "Started all workers." } else { "No installed workers found." }
    & $scheduleRefresh
})

$restartAllBtn.Add_Click({
    foreach ($r in $rows) { Stop-WorkerTask $r.Worker.TaskName | Out-Null }
    $statusLine.Text = "Restarting all workers..."
    $restartTimer.Stop()
    $restartTimer.Start()
})

$stopAllBtn.Add_Click({
    foreach ($r in $rows) { Stop-WorkerTask $r.Worker.TaskName | Out-Null }
    $statusLine.Text = "Stopped all workers."
    & $scheduleRefresh
})

$openSiteBtn.Add_Click({ Start-Process "https://deeter.ai" })
$refreshLanesBtn.Add_Click({ Update-LanesAsync })
$studioNowBtn.Add_Click({ Start-Process "https://deeter.ai/apps/issues/now" })
$openLabBtn.Add_Click({ Start-Process "https://deeter.ai/lab" })

$form.Add_Shown({
    if ($AutoStart) {
        foreach ($r in $rows) { Start-WorkerTask $r.Worker.TaskName | Out-Null }
        & $scheduleRefresh
    } else {
        & $refreshStatus
    }
    Set-ActiveTab $(if ($OpenLanes) { "lanes" } else { "workers" })
    $lanesTimer.Start()
    $form.Activate()
})

$form.Add_FormClosed({
    $labTimer.Stop(); $labTimer.Dispose()
    $timer.Stop(); $timer.Dispose()
    $lanesTimer.Stop(); $lanesTimer.Dispose()
    $delayedRefresh.Stop(); $delayedRefresh.Dispose()
    $restartTimer.Stop(); $restartTimer.Dispose()
})
[System.Windows.Forms.Application]::Run($form)
