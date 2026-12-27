# Deeter Workers desktop control app for Windows (Codex worker + Ask Deeter companion).
# Installed by scripts\install_deeter_launcher.ps1 into %LOCALAPPDATA%\Dieter\deeter_workers_app.ps1.
param([switch]$AutoStart)

$ErrorActionPreference = "SilentlyContinue"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$dieterDir = Join-Path $env:LOCALAPPDATA "Dieter"
$iconPath = Join-Path $dieterDir "deeter_workers.ico"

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
        Description = "Connects /ask to your ChatGPT subscription"
        Required    = $true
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

$rowHeight = 72
$formHeight = 200 + ($visibleWorkers.Count * $rowHeight)

$form = New-Object System.Windows.Forms.Form
$form.Text = "Deeter Workers"
$form.Size = New-Object System.Drawing.Size(480, $formHeight)
$form.MinimumSize = $form.Size
$form.MaximumSize = $form.Size
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
$form.MaximizeBox = $false
$form.BackColor = [System.Drawing.Color]::FromArgb(20, 24, 32)
$form.ForeColor = [System.Drawing.Color]::FromArgb(238, 242, 248)
$form.Font = New-Object System.Drawing.Font("Segoe UI", 9.5)
if (Test-Path $iconPath) {
    try { $form.Icon = New-Object System.Drawing.Icon($iconPath) } catch {}
}

$title = New-Object System.Windows.Forms.Label
$title.Text = "Deeter Workers"
$title.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 14)
$title.Location = New-Object System.Drawing.Point(20, 14)
$title.Size = New-Object System.Drawing.Size(300, 28)
$form.Controls.Add($title)

$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = "Manage your local Codex build worker and Ask Deeter companion."
$subtitle.ForeColor = [System.Drawing.Color]::FromArgb(155, 166, 184)
$subtitle.Location = New-Object System.Drawing.Point(20, 42)
$subtitle.Size = New-Object System.Drawing.Size(430, 20)
$form.Controls.Add($subtitle)

$rows = @()
$y = 74
foreach ($w in $visibleWorkers) {
    $card = New-Object System.Windows.Forms.Panel
    $card.Location = New-Object System.Drawing.Point(20, $y)
    $card.Size = New-Object System.Drawing.Size(424, 62)
    $card.BackColor = [System.Drawing.Color]::FromArgb(30, 36, 48)
    $form.Controls.Add($card)

    $dot = New-Object System.Windows.Forms.Label
    $dot.Text = [char]0x25CF
    $dot.Font = New-Object System.Drawing.Font("Segoe UI", 13)
    $dot.Location = New-Object System.Drawing.Point(10, 16)
    $dot.Size = New-Object System.Drawing.Size(22, 26)
    $card.Controls.Add($dot)

    $nameLbl = New-Object System.Windows.Forms.Label
    $nameLbl.Text = $w.Label
    $nameLbl.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 10)
    $nameLbl.Location = New-Object System.Drawing.Point(34, 8)
    $nameLbl.Size = New-Object System.Drawing.Size(210, 20)
    $card.Controls.Add($nameLbl)

    $metaLbl = New-Object System.Windows.Forms.Label
    $metaLbl.Text = $w.Description
    $metaLbl.Font = New-Object System.Drawing.Font("Segoe UI", 8.5)
    $metaLbl.ForeColor = [System.Drawing.Color]::FromArgb(155, 166, 184)
    $metaLbl.Location = New-Object System.Drawing.Point(34, 30)
    $metaLbl.Size = New-Object System.Drawing.Size(230, 22)
    $card.Controls.Add($metaLbl)

    $badge = New-Object System.Windows.Forms.Label
    $badge.Text = "..."
    $badge.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 8.5)
    $badge.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight
    $badge.Location = New-Object System.Drawing.Point(250, 18)
    $badge.Size = New-Object System.Drawing.Size(80, 24)
    $card.Controls.Add($badge)

    $toggleBtn = New-Object System.Windows.Forms.Button
    $toggleBtn.Text = "Start"
    $toggleBtn.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $toggleBtn.FlatAppearance.BorderSize = 0
    $toggleBtn.BackColor = [System.Drawing.Color]::FromArgb(49, 60, 78)
    $toggleBtn.ForeColor = [System.Drawing.Color]::White
    $toggleBtn.Location = New-Object System.Drawing.Point(338, 16)
    $toggleBtn.Size = New-Object System.Drawing.Size(74, 30)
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
$statusLine.ForeColor = [System.Drawing.Color]::FromArgb(155, 166, 184)
$statusLine.Location = New-Object System.Drawing.Point(20, $y)
$statusLine.Size = New-Object System.Drawing.Size(424, 20)
$form.Controls.Add($statusLine)

$btnY = $y + 26

function New-ActionButton([string]$text, [int]$x, [int]$width, [System.Drawing.Color]$bg) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text
    $b.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $b.FlatAppearance.BorderSize = 0
    $b.BackColor = $bg
    $b.ForeColor = [System.Drawing.Color]::White
    $b.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 9.5)
    $b.Location = New-Object System.Drawing.Point($x, $btnY)
    $b.Size = New-Object System.Drawing.Size($width, 34)
    $form.Controls.Add($b)
    return $b
}

$startAllBtn   = New-ActionButton "Start All"   20  104 ([System.Drawing.Color]::FromArgb(22, 163, 74))
$restartAllBtn = New-ActionButton "Restart All" 132 104 ([System.Drawing.Color]::FromArgb(37, 99, 235))
$stopAllBtn    = New-ActionButton "Stop All"    244 90  ([System.Drawing.Color]::FromArgb(185, 28, 28))
$openSiteBtn   = New-ActionButton "Open Site"   342 102 ([System.Drawing.Color]::FromArgb(51, 65, 85))

$logsLink = New-Object System.Windows.Forms.LinkLabel
$logsLink.Text = "Open logs folder"
$logsLink.LinkColor = [System.Drawing.Color]::FromArgb(125, 211, 252)
$logsLink.Location = New-Object System.Drawing.Point(20, ($btnY + 42))
$logsLink.Size = New-Object System.Drawing.Size(140, 20)
$logsLink.Add_LinkClicked({
    if (Test-Path $dieterDir) { Start-Process explorer.exe $dieterDir }
})
$form.Controls.Add($logsLink)

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 5000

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

$openSiteBtn.Add_Click({
    Start-Process "https://askdieter.ai"
})

$form.Add_Shown({
    if ($AutoStart) {
        foreach ($r in $rows) { Start-WorkerTask $r.Worker.TaskName | Out-Null }
        & $scheduleRefresh
    } else {
        & $refreshStatus
    }
    $form.Activate()
})

$form.Add_FormClosed({
    $timer.Stop(); $timer.Dispose()
    $delayedRefresh.Stop(); $delayedRefresh.Dispose()
    $restartTimer.Stop(); $restartTimer.Dispose()
})
[System.Windows.Forms.Application]::Run($form)
