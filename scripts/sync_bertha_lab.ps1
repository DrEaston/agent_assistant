#requires -Version 5.1
# Run on Bertha as the companion user. Preview with -WhatIf.
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$RepoPath,
    [string]$CompanionRoot = (Join-Path $env:USERPROFILE 'Deeter\companion'),
    [ValidateNotNullOrEmpty()][string]$TaskName = 'Deeter Ask - Bertha P24',
    [switch]$NoPull,
    [switch]$OnlyIfChanged,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 can leave PSScriptRoot empty in parameter defaults with -File.
if (-not $RepoPath) { $RepoPath = Join-Path $PSScriptRoot '..' }

function Assert-LabIdle {
    if ($Force) { return }
    # LabRunner saves the checkpoint before spawning its supervisor. An empty
    # journal or a terminal event awaiting acknowledgement is idle.
    $local = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:USERPROFILE }
    $journal = Join-Path $local 'Dieter\lab-state\current.json'
    if (Test-Path -LiteralPath $journal) {
        $saved = Get-Content -LiteralPath $journal -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($null -eq $saved -or $saved.id -or $saved.checkpoint) {
            throw 'Lab has an unfinished run. Wait for it to finish or explicitly use -Force.'
        }
    }
    # Also catch standalone jobs and supervisors left running after a restart.
    $jobs = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" | Where-Object {
        $_.CommandLine -match 'lab_runner\.py"?\s+--supervise\b|(?:ask_deeter|calcium)_bakeoff[.\\/]'
    }
    if ($jobs) { throw 'A Lab process is running. Wait for it to finish or explicitly use -Force.' }
}

function Assert-RegularPath($Item) {
    if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing to follow a link in the sync tree: $($Item.FullName)"
    }
}

# Replace the directory entry atomically. A failed copy cannot truncate the
# installed file, and replacing one hard link leaves the others alone.
function Install-LabModule($Source, $Target, [string]$Content) {
    $folder = [IO.Path]::GetDirectoryName($Target)
    [IO.Directory]::CreateDirectory($folder) | Out-Null
    $temp = Join-Path $folder ([IO.Path]::GetRandomFileName())
    try {
        if ($null -eq $Source) {
            [IO.File]::WriteAllText($temp, $Content, $utf8)
        } else {
            [IO.File]::Copy($Source, $temp)
        }
        if ([IO.File]::Exists($Target)) {
            [IO.File]::Replace($temp, $Target, [System.Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Move($temp, $Target)
        }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

# Back up local customizations too, without making extra copies of credentials.
$privateName = 'token|credential|secret|password|api[_-]?key|^\.env|[.](pem|key|pfx)$'
function Backup-LabFolder($Source, $Destination) {
    New-Item -ItemType Directory -Path $Destination | Out-Null
    foreach ($entry in Get-ChildItem -LiteralPath $Source -Force) {
        Assert-RegularPath $entry
        if ($entry.Name -match $privateName) { continue }
        $target = Join-Path $Destination $entry.Name
        if ($entry.PSIsContainer) {
            Backup-LabFolder $entry.FullName $target
        } else {
            [IO.File]::Copy($entry.FullName, $target)
        }
    }
}

function Add-LabHashes($Folder, $Hashes) {
    foreach ($entry in Get-ChildItem -LiteralPath $Folder -Force) {
        Assert-RegularPath $entry
        if ($entry.PSIsContainer) {
            Add-LabHashes $entry.FullName $Hashes
        } elseif ($entry.Extension -ceq '.py') {
            $key = $entry.FullName.Substring($lab.Length + 1).Replace('\', '/')
            $hash = Get-FileHash -LiteralPath $entry.FullName -Algorithm SHA256 -ErrorAction Stop
            $Hashes.Add($key, $hash.Hash.ToLowerInvariant())
        }
    }
}

$repo = (Get-Item -LiteralPath $RepoPath).FullName
$root = (Get-Item -LiteralPath $CompanionRoot).FullName
$lab = Join-Path $root 'lab-v2'
Assert-RegularPath (Get-Item -LiteralPath $lab)
$action = if ($NoPull) { 'Use local checkout' } else { 'Fast-forward main' }
if (-not $PSCmdlet.ShouldProcess($lab, "$action, back up Lab and p24.py, sync modules and hardware probe, refresh manifest.json and PINNED, restart $TaskName")) {
    return
}

if ($OnlyIfChanged -and ($NoPull -or $Force)) {
    throw 'Automatic updates require an idle Lab and an upstream check.'
}
# The desktop button and scheduler can fire together.
$mutex = [Threading.Mutex]::new($false, 'Local\DeeterBerthaLabSync')
$owned = $false
$oldPrompt = $env:GIT_TERMINAL_PROMPT
try {
try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
if (-not $owned) { throw 'A Lab update is already running.' }
Assert-LabIdle
$launcher = Join-Path $root 'p24.py'
Assert-RegularPath (Get-Item -LiteralPath $launcher -Force)
# Decode strictly and retain any UTF-8 BOM, comments and original line endings.
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$originalText = $utf8.GetString([IO.File]::ReadAllBytes($launcher))
$pins = [regex]::Matches($originalText, '(?m)^(?:\uFEFF)?PINNED[ \t]*=[ \t]*(?<dict>\{[^\r\n]*?\})[ \t]*(?:#[^\r\n]*)?\r?$')
if ($pins.Count -ne 1) { throw 'Expected exactly one PINNED = {...} line in p24.py.' }
$dict = $pins[0].Groups['dict']
$taskPattern = [WildcardPattern]::Escape($TaskName)
$tasks = @(Get-ScheduledTask -TaskName $taskPattern |
    Where-Object { $_.TaskName -eq $TaskName })
if ($tasks.Count -ne 1 -or $tasks[0].State -notin @('Ready', 'Running')) {
    throw 'Expected one enabled companion task, ready or running.'
}
$task = $tasks[0]
$pending = Join-Path $root '.lab-sync-pending'
if (-not $NoPull) {
    $branch = git -C $repo branch --show-current
    if ($LASTEXITCODE -ne 0 -or $branch -ne 'main') { throw 'Use a checkout of main.' }
    $before = git -C $repo rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or !$before) { throw 'Cannot read local main.' }
    $env:GIT_TERMINAL_PROMPT = '0'
    git -C $repo pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Could not fast-forward main.' }
    $head = git -C $repo rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or !$head) { throw 'Cannot read updated main.' }
    $upstream = git -C $repo rev-parse FETCH_HEAD
    if ($LASTEXITCODE -ne 0 -or $head -ne $upstream) { throw 'Local HEAD differs from upstream main.' }
}

# P24 imports the display probe from lab-v2/scripts. Keep the local GPU gate separate.
$packages = @('scripts/ask_deeter_bakeoff', 'scripts/calcium_bakeoff')
$modules = @('core/chat/lab_recipes.py', 'core/chat/lab_scoring.py', 'core/chat/lab_crash.py',
             'core/chat/lab_trials.py', 'scripts/lab_evidence.py', 'scripts/lab_backup.py')
if (-not $OnlyIfChanged) { $modules += 'scripts/research_probe.py' }
$protected = @('p24.py', 'bertha_gpu.py', 'bertha_lab.py', 'lab_runner.py', 'manifest.json')
foreach ($package in $packages) {
    $files = @(git -C $repo ls-tree --name-only "HEAD:$package")
    if ($LASTEXITCODE -ne 0 -or $files -notcontains 'run_bakeoff.py') {
        throw "Incomplete bake-off package: $package"
    }
    foreach ($name in $files) {
        if ($name -cmatch '^[A-Za-z_]\w*\.py$' -and $name -notin $protected -and $name -notmatch $privateName) {
            $modules += "$package/$name"
        }
    }
}
# Older P24 installations have a customized runner. Add only the two crash
# hooks to the known event and poll sites. Never replace the local GPU gate.
$runner = Join-Path $lab 'scripts/lab_runner.py'
$upgrade = $null
if (Test-Path -LiteralPath $runner) {
    Assert-RegularPath (Get-Item -LiteralPath $runner)
    $originalRunner = $utf8.GetString([IO.File]::ReadAllBytes($runner))
    if (!$originalRunner.Contains('from core.chat.lab_crash import read_crash')) {
        $save = '(?m)^        self\._save\(\{"event": event\}\)(?=\r?\n        self.run = None\r?$)'
        $finish = '(?m)^        self\._finish\("failed", "crashed"\)(?=\r?\n\r?\n    def step\(self, directive\):)'
        if ([regex]::Matches($originalRunner, $save).Count -ne 1 -or
            [regex]::Matches($originalRunner, $finish).Count -ne 1 -or
            !$originalRunner.Contains('def _terminal(self, run_id, state, note="", scorecard=None, version=""):') -or
            !$originalRunner.Contains('if code == 0:')) {
            throw 'Unknown local Lab runner. Cannot safely add crash reporting.'
        }
        $newline = if ($originalRunner.Contains("`r`n")) { "`r`n" } else { "`n" }
        $hook = @('        if note == "crashed" and self.run:',
                  '            from core.chat.lab_crash import read_crash',
                  '            event["crash"] = read_crash(self.run["log"], self.run.get("exit_code"))',
                  '$0') -join $newline
        $upgrade = [regex]::Replace($originalRunner, $save, $hook)
        $upgrade = [regex]::Replace($upgrade, $finish, '        run["exit_code"] = code' + $newline + '$0')
    }
    # Add only the three evidence calls to a recognized local runner.
    $candidate = if ($upgrade) { $upgrade } else { $originalRunner }
    if (!$candidate.Contains('lab_evidence.save(self, data)')) {
        $newline = if ($candidate.Contains("`r`n")) { "`r`n" } else { "`n" }
        $hooks = [ordered]@{
            '    def _save(self, data):' = @('    def _save(self, data):',
                '        from scripts import lab_evidence', '        lab_evidence.save(self, data)')
            '        return self.events[:]' = @('        from scripts import lab_evidence',
                '        return self.events[:] or lab_evidence.outgoing(self)')
            '        directive = directive or {}' = @('        directive = directive or {}',
                '        from scripts import lab_evidence', '        lab_evidence.acknowledge(self, directive)')
        }
        foreach ($key in $hooks.Keys) {
            $pattern = '(?m)^' + [regex]::Escape($key) + '(?=\r?$)'
            if ([regex]::Matches($candidate, $pattern).Count -ne 1) {
                throw 'Unknown Lab runner. Cannot safely install evidence sync.'
            }
            $candidate = [regex]::Replace($candidate, $pattern, ($hooks[$key] -join $newline))
        }
        $upgrade = $candidate
    }
}
if ($OnlyIfChanged) {
    # A pull may succeed before a late idle check or a copy fails. Retry that
    # range on the next tick even though the checkout already advanced.
    if (Test-Path -LiteralPath $pending) {
        Assert-RegularPath (Get-Item -LiteralPath $pending -Force)
        $before = Get-Content -LiteralPath $pending -Raw
        if ($before -notmatch '^[0-9a-f]{40,64}$') { throw 'Invalid pending Lab revision.' }
        git -C $repo merge-base --is-ancestor $before $head
        if ($LASTEXITCODE -ne 0) { throw 'Pending Lab revision is not on main.' }
    }
    $changes = @(git -C $repo diff --name-only --no-renames $before $head -- $modules)
    if ($LASTEXITCODE -ne 0) { throw 'Could not check Lab changes.' }
    if (-not $changes.Count -and !$upgrade) {
        Write-Host 'No Lab changes.'
        return
    }
    if (-not (Test-Path -LiteralPath $pending)) {
        Install-LabModule $null $pending $before
    }
}
git -C $repo ls-files --error-unmatch -- $modules | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Lab modules must be tracked in Git.' }
git -C $repo diff --quiet HEAD -- $modules
if ($LASTEXITCODE -ne 0) { throw 'Commit or set aside local Lab changes before syncing.' }
foreach ($relative in $modules) {
    $source = Get-Item -LiteralPath (Join-Path $repo $relative)
    Assert-RegularPath $source
    $target = Join-Path $lab $relative
    if ($source.PSIsContainer -or (Test-Path -LiteralPath $target -PathType Container)) {
        throw "Expected a module file: $relative"
    }
}

$backup = Join-Path $root ('backup-before-sync-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backup | Out-Null
Backup-LabFolder $lab (Join-Path $backup 'lab-v2')
[IO.File]::Copy($launcher, (Join-Path $backup 'p24.py'))
Write-Host "Backup saved in $backup"
$task = Get-ScheduledTask -TaskName $taskPattern -TaskPath $task.TaskPath
if ($task.State -notin @('Ready', 'Running')) { throw 'Companion task is unavailable.' }
Assert-LabIdle
$changed = @()
$wasRunning = $task.State -eq 'Running'
try {
    if ($wasRunning) {
        Stop-ScheduledTask -InputObject $task
        $limit = (Get-Date).AddSeconds(15)
        while ((Get-ScheduledTask -TaskName $taskPattern -TaskPath $task.TaskPath).State -ne 'Ready') {
            if ((Get-Date) -ge $limit) { throw 'Companion did not stop. No modules changed.' }
            Start-Sleep -Milliseconds 250
        }
    }
    Assert-LabIdle
    foreach ($relative in $modules) {
        Install-LabModule (Join-Path $repo $relative) (Join-Path $lab $relative)
        $changed += "lab-v2/$relative"
    }
    if ($upgrade) {
        if (!$originalRunner.Equals($utf8.GetString([IO.File]::ReadAllBytes($runner)))) {
            throw 'Lab runner changed during sync. Retry with a stable runner.'
        }
        Install-LabModule $null $runner $upgrade
        $changed += 'lab-v2/scripts/lab_runner.py'
    }
    $revision = if (!$NoPull -and $head -cmatch '^[a-f0-9]{40}$') { $head } else { '' }
    Install-LabModule $null (Join-Path $lab 'lab-revision.txt') $revision
    $changed += 'lab-v2/lab-revision.txt'
    # JSON string pairs are also a Python dictionary literal. Generate both
    # from the same installed bytes, including local-only Python modules.
    $hashes = [ordered]@{}
    Add-LabHashes $lab $hashes
    if (-not $originalText.Equals($utf8.GetString([IO.File]::ReadAllBytes($launcher)))) {
        throw 'p24.py changed during sync. Retry with a stable launcher.'
    }
    $json = ConvertTo-Json -InputObject $hashes -Compress
    $updated = $originalText.Remove($dict.Index, $dict.Length).Insert($dict.Index, $json)
    Install-LabModule $null (Join-Path $lab 'manifest.json') $json
    $changed += 'lab-v2/manifest.json'
    Install-LabModule $null $launcher $updated
    $changed += 'p24.py'
} catch {
    # Restore only this sync's files before allowing the companion to run.
    foreach ($relative in $changed) {
        $original = Join-Path $backup $relative
        $target = Join-Path $root $relative
        if ([IO.File]::Exists($original)) {
            Install-LabModule $original $target
        } else {
            [IO.File]::Delete($target)
        }
    }
    if ($wasRunning) { Start-ScheduledTask -InputObject $task }
    throw
}
Start-ScheduledTask -InputObject $task
if ($OnlyIfChanged -and (Test-Path -LiteralPath $pending)) {
    [IO.File]::Delete($pending)
}
Write-Host "Updated $($modules.Count) Lab modules and started $TaskName."
} finally {
    $env:GIT_TERMINAL_PROMPT = $oldPrompt
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
