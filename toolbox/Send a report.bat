@echo off
:: Sends your Retro Cloud admin a plain-text report of this PC's Retro Cloud setup (Syncthing, emulators, recent errors; never a save file)
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_REP_TEST pause
exit /b
##PS##
# Retro Cloud: send a report. Reads (never changes) this PC's Retro Cloud setup and writes a plain-text summary into
# the Retro Cloud box inside its Retro Cloud ROMs folder (.retrocloud-steam\report.txt), which Syncthing carries to
# the hub: it shows in the admin's Inbox on the dashboard. No save file, game or password is ever in it: folder
# paths, Syncthing's state, which emulators are where (and where they save), recent errors.
# With no Retro Cloud ROMs folder on this PC, it's saved on the Desktop instead, to send by hand.
#
# For checking it elsewhere: RC_REP_TEST=1, RC_REP_ST_HOME (Syncthing's settings folder), RC_REP_HUB, RC_REP_ROOTS /
# RC_REP_DOCS (where emulators are looked for), RC_REP_OUT (where the summary of what it did goes).
$ErrorActionPreference = 'Stop'
$Test = $env:RC_REP_TEST -eq '1'
$Hub = if ($env:RC_REP_HUB) { $env:RC_REP_HUB } else { '__RC_HUB_ID__' }   # this hub's Syncthing device ID: filled in as the dashboard sends the script
$Docs = if ($env:RC_REP_DOCS) { $env:RC_REP_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$Lines = New-Object System.Collections.Generic.List[string]
function Add($text = '') { $Lines.Add($text) }
function Head($text) { Add ''; Add "== $text" }
function Safe([scriptblock]$b, $what) { try { & $b } catch { Add "  (couldn't read $what`: $($_.Exception.Message))" } }

# ---------------------------------------------------------------- Syncthing on this PC (read only)

$StLog = $null
function Find-StHome {
    if ($env:RC_REP_ST_HOME) { return $env:RC_REP_ST_HOME }
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name like 'syncthing%'" -ErrorAction SilentlyContinue)) {
        $cl = [string]$p.CommandLine
        if ($cl -match '--log-file[= ]"?([^"]+?)"?(?:\s+--|\s*$)') { $script:StLog = $Matches[1] }
        if ($cl -match '--?(?:home|config)[= ]"?([^"]+?)"?(?:\s+--|\s*$)') { if (Test-Path -LiteralPath (Join-Path $Matches[1] 'config.xml')) { return $Matches[1] } }
    }
    foreach ($c in @((Join-Path $env:LOCALAPPDATA 'Syncthing'), (Join-Path $env:LOCALAPPDATA 'Syncthing\home'), (Join-Path $env:APPDATA 'Syncthing'),
                     (Join-Path $env:LOCALAPPDATA 'SyncTrayzor'), (Join-Path $env:USERPROFILE '.config\syncthing'))) {
        if (Test-Path -LiteralPath (Join-Path $c 'config.xml')) { return $c }
    }
    return $null
}
function Connect-St($stHome) {
    [xml]$x = [IO.File]::ReadAllText((Join-Path $stHome 'config.xml'))
    $gui = $x.configuration.gui
    $addr = ([string]$gui.address) -replace '^0\.0\.0\.0', '127.0.0.1' -replace '^\[::\]', '127.0.0.1'
    $tls = [string]$gui.tls -eq 'true'
    if ($tls) { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; [Net.ServicePointManager]::ServerCertificateValidationCallback = { $true } }
    $script:Base = $(if ($tls) { 'https://' } else { 'http://' }) + $addr
    $script:Key = [string]$gui.apikey
}
function St($method, $path) {
    $r = Invoke-RestMethod -Method $method -Uri "$script:Base$path" -Headers @{ 'X-API-Key' = $script:Key } -UseBasicParsing -TimeoutSec 30
    return $r   # returned from a variable so a list is handed on item by item (Windows PowerShell 5.1)
}

# ---------------------------------------------------------------- emulators (as in the other Toolbox scripts)

$ExeNames = [ordered]@{
    'retroarch.exe' = 'RetroArch'; 'visualboyadvance-m.exe' = 'VBA-M'; 'mgba.exe' = 'mGBA'; 'melonds.exe' = 'melonDS'
    'duckstation*.exe' = 'DuckStation'; 'pcsx2*.exe' = 'PCSX2'; 'ppssppwindows*.exe' = 'PPSSPP'; 'project64.exe' = 'Project64'
    'azahar.exe' = 'Azahar'; 'citra-qt.exe' = 'Citra'; 'dolphin.exe' = 'Dolphin'; 'cemu.exe' = 'Cemu'; 'ryujinx.exe' = 'Ryujinx'
    'xenia.exe' = 'Xenia'; 'xenia_canary.exe' = 'Xenia'; 'steam.exe' = 'Steam'
}
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer', 'steamapps')
function Find-Emulators {
    $roots = @()
    if ($env:RC_REP_ROOTS) { $roots = @($env:RC_REP_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 5 } }) }
    else {
        foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $roots += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
        foreach ($p in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'), (Join-Path $env:USERPROFILE 'scoop\apps'),
                         (Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), $Docs)) { if ($p) { $roots += @{ Path = $p; Depth = 5 } } }
    }
    $found = [ordered]@{}; $seen = @{}
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root.Path)) { continue }
        $stack = New-Object System.Collections.Stack
        $stack.Push(@{ Dir = (New-Object IO.DirectoryInfo($root.Path)); Depth = 0 })
        while ($stack.Count) {
            $at = $stack.Pop()
            $k = $at.Dir.FullName.ToLowerInvariant()
            if ($seen.ContainsKey($k)) { continue }
            $seen[$k] = $true
            try { $files = $at.Dir.GetFiles('*.exe') } catch { continue }
            foreach ($f in $files) { foreach ($pat in $ExeNames.Keys) { if ($f.Name -like $pat) {
                $emu = $ExeNames[$pat]; if (-not $found.Contains($emu)) { $found[$emu] = @() }
                if ($found[$emu] -notcontains $f.FullName) { $found[$emu] += $f.FullName } } } }
            if ($at.Depth -ge $root.Depth) { continue }
            try { $dirs = $at.Dir.GetDirectories() } catch { continue }
            foreach ($d in $dirs) {
                if ($d.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
                if ($SkipDirs -contains $d.Name.ToLowerInvariant()) { continue }
                $stack.Push(@{ Dir = $d; Depth = $at.Depth + 1 })
            }
        }
    }
    return $found
}
function Version-Of($exe) {
    try { $v = (Get-Item -LiteralPath $exe).VersionInfo; $s = ([string]$v.ProductVersion).Trim(); if (-not $s) { $s = ([string]$v.FileVersion).Trim() }; if ($s) { return $s } } catch { }
    return 'version unknown'
}
function Tail($path, $n, $pattern = $null) {
    if (-not $path -or -not (Test-Path -LiteralPath $path)) { return @() }
    try {
        $fs = New-Object IO.FileStream($path, 'Open', 'Read', 'ReadWrite')   # the log is still being written: shared read
        $len = $fs.Length; $start = [Math]::Max(0, $len - 400KB); [void]$fs.Seek($start, 'Begin')
        $sr = New-Object IO.StreamReader($fs); $text = $sr.ReadToEnd(); $sr.Close()
    } catch { return @() }
    $lines = $text -split "`r?`n" | Where-Object { $_ }
    if ($pattern) { $lines = $lines | Where-Object { $_ -match $pattern } }
    return @($lines | Select-Object -Last $n)
}
# Anything that looks like a secret is never written (API keys, passwords, tokens), whatever line it's in.
function Clean($s) { return ([string]$s) -replace '(?i)(apikey|api_key|password|passwd|token|secret)(["''\s:=>]+)[^\s"''<,]+', '$1$2(hidden)' }

# ---------------------------------------------------------------- the report

$outFile = $null
try {
    Write-Host ''
    Write-Host '  Retro Cloud: send a report' -ForegroundColor Cyan
    Write-Host '  Reads this PC''s Retro Cloud setup (nothing is changed) and sends your Retro Cloud admin a plain-text summary.'
    Write-Host '  No save file, game or password goes in it.'
    Write-Host ''
    $now = Get-Date
    Add "Retro Cloud report from $env:COMPUTERNAME (Windows user $env:USERNAME), $($now.ToString('yyyy-MM-dd HH:mm')) $([TimeZoneInfo]::Local.StandardName)"
    Safe { $os = Get-CimInstance Win32_OperatingSystem; Add "Windows: $($os.Caption) $($os.Version), last started $($os.LastBootUpTime.ToString('yyyy-MM-dd HH:mm'))" } 'Windows'
    Safe { foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { Add ("Drive {0} {1:N0} GB free of {2:N0} GB" -f $d.Name, ($d.AvailableFreeSpace / 1GB), ($d.TotalSize / 1GB)) } } } 'drives'

    Head 'Syncthing'
    $romsPath = $null
    $stHome = Find-StHome
    if (-not $stHome) { Add '  Not set up on this PC (no Syncthing settings found).' }
    else {
        Add "  Settings: $stHome"
        Connect-St $stHome
        $up = $true
        try { [void](St GET '/rest/system/ping') } catch { $up = $false; Add '  NOT RUNNING right now.' }
        if ($up) {
            Safe {
                $s = St GET '/rest/system/status'
                $v = St GET '/rest/system/version'
                Add "  Running: $($v.version), up $([int]($s.uptime / 3600)) h, this PC's id $($s.myID)"
            } 'its status'
            Safe {
                $c = (St GET '/rest/system/connections').connections.$Hub
                $dev = @(St GET '/rest/config/devices') | Where-Object { $_.deviceID -eq $Hub } | Select-Object -First 1
                if (-not $dev) { Add '  Retro Cloud (the hub): NOT ADDED as a device.' }
                else { Add "  Retro Cloud (the hub): $(if ($c.connected) { 'connected' + $(if ($c.address) { ' via ' + $c.address }) } else { 'NOT connected' })$(if ($dev.paused) { ', PAUSED' })$(if (@($dev.ignoredFolders).Count) { ', ignored folders: ' + ((@($dev.ignoredFolders) | ForEach-Object { $_.id }) -join ', ') })" }
            } 'the hub''s connection'
            Safe {
                $pend = St GET '/rest/cluster/pending/folders'
                $offered = @($pend.PSObject.Properties | Where-Object { $_.Value.offeredBy.PSObject.Properties.Name -contains $Hub } | ForEach-Object { $_.Name })
                if ($offered.Count) { Add "  Offered by Retro Cloud but not added: $($offered -join ', ')" }
            } 'offered folders'
            Head 'Folders'
            Safe {
                foreach ($f in @(St GET '/rest/config/folders')) {
                    $shared = @($f.devices | Where-Object { $_.deviceID -eq $Hub }).Count -gt 0
                    $state = ''; $errs = 0; $need = 0; $files = 0
                    try { $st = St GET "/rest/db/status?folder=$([uri]::EscapeDataString($f.id))"; $state = $st.state; $need = $st.needFiles; $files = $st.localFiles; if ($st.error) { $state += " ($($st.error))" } } catch { $state = 'unknown' }
                    try { $errs = @((St GET "/rest/folder/errors?folder=$([uri]::EscapeDataString($f.id))").errors | Where-Object { $_ }).Count } catch { }
                    $flags = @()
                    if (-not $shared) { $flags += 'NOT shared with Retro Cloud' }
                    if ($f.paused) { $flags += 'PAUSED' }
                    if ($f.type -ne 'sendreceive') { $flags += $f.type }
                    if (-not (Test-Path -LiteralPath $f.path)) { $flags += 'FOLDER MISSING' }
                    if ($errs) { $flags += "$errs file(s) won't sync" }
                    if ($need) { $flags += "$need file(s) still to download" }
                    Add ("  {0} ({1}): {2} | {3}, {4} file(s){5}" -f $f.label, $f.id, $f.path, $state, $files, $(if ($flags.Count) { ' | ' + ($flags -join ', ') } else { '' }))
                    if ($f.id -like 'roms-*' -and $shared) { $script:romsPath = $f.path }
                }
            } 'the folders'
        }
    }
    if (-not $romsPath -and $stHome) {
        # Syncthing not running: its settings file still says where the ROMs folder is
        Safe { [xml]$x = [IO.File]::ReadAllText((Join-Path $stHome 'config.xml')); $r = @($x.configuration.folder | Where-Object { $_.id -like 'roms-*' }) | Select-Object -First 1; if ($r) { $script:romsPath = [string]$r.path } } 'the ROMs folder'
    }
    if (-not $StLog -and $stHome) { foreach ($c in @((Join-Path $stHome 'syncthing.log'), (Join-Path (Split-Path -Parent $stHome) 'syncthing.log'))) { if (Test-Path -LiteralPath $c) { $StLog = $c; break } } }
    $warn = Tail $StLog 25 '(?i)\b(WARNING|WRN|ERROR|ERR|INFO: Failed)'
    if ($warn.Count) { Head 'Syncthing''s recent warnings'; foreach ($l in $warn) { Add ('  ' + (Clean $l)) } }

    Head 'Emulators'
    Write-Host '  Looking for emulators (this takes a moment)...'
    $found = Find-Emulators
    if (-not $found.Count) { Add '  None found.' }
    foreach ($emu in $found.Keys) { foreach ($exe in $found[$emu]) { Add "  $emu $(Version-Of $exe): $exe" } }

    Head 'Toolbox scripts run before'
    $marks = @()
    foreach ($emu in $found.Keys) {
        foreach ($exe in $found[$emu]) {
            $d = Split-Path -Parent $exe
            $marks += @(Get-ChildItem -LiteralPath $d -Recurse -Depth 3 -File -Filter '*.before-*' -ErrorAction SilentlyContinue | Select-Object -First 20 | ForEach-Object { $_.FullName })
        }
    }
    foreach ($p in @((Join-Path $env:APPDATA 'Dolphin Emulator\Config'), (Join-Path $env:APPDATA 'mGBA'), (Join-Path $env:LOCALAPPDATA 'visualboyadvance-m'), (Join-Path $Docs 'DuckStation'))) {
        if (Test-Path -LiteralPath $p) { $marks += @(Get-ChildItem -LiteralPath $p -File -Filter '*.before-*' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }) }
    }
    $marks = @($marks | Select-Object -Unique)
    if ($marks.Count) { foreach ($m in ($marks | Select-Object -First 30)) { Add "  $m" } } else { Add '  None (no backups from the Xbox controller setup or BIOS installer found).' }

    Head 'Retro Cloud Steam helper'
    $rh = Join-Path $env:LOCALAPPDATA 'RetroCloudSteam'
    if (-not (Test-Path -LiteralPath $rh)) { Add '  Not set up on this PC.' }
    else {
        Safe {
            $cfg = [IO.File]::ReadAllText((Join-Path $rh 'config.json')) | ConvertFrom-Json
            Add "  Set up for: $($cfg.device), Steam at $($cfg.steam), ROMs at $($cfg.roms)"
            foreach ($p in $cfg.emulators.PSObject.Properties) { if ($p.Value) { Add "    $($p.Name): $($p.Value.exe) $($p.Value.launch)" } }
        } 'its settings'
        $running = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*RetroCloudSteam*steam_helper.py*' }).Count
        Add "  Helper running now: $(if ($running) { 'yes' } else { 'NO' })"
        foreach ($l in (Tail (Join-Path $rh 'helper.log') 15)) { Add ('    ' + (Clean $l)) }
    }

    if ($romsPath) { Add ''; Add "Retro Cloud ROMs folder: $romsPath" }

    # ---------------------------------------------------------------- send it
    $text = ($Lines | ForEach-Object { Clean $_ }) -join "`r`n"
    if ($romsPath -and (Test-Path -LiteralPath $romsPath)) {
        $box = Join-Path $romsPath '.retrocloud-steam'
        New-Item -ItemType Directory -Force -Path $box | Out-Null
        $outFile = Join-Path $box 'report.txt'
        [IO.File]::WriteAllText($outFile, $text, (New-Object Text.UTF8Encoding($false)))
        $sent = $true
        try { $rid = @(St GET '/rest/config/folders' | Where-Object { $_.id -like 'roms-*' })[0].id; if ($rid) { [void](St POST "/rest/db/scan?folder=$([uri]::EscapeDataString($rid))&sub=.retrocloud-steam") } } catch { }
        Write-Host "  Sent. It reaches your Retro Cloud admin's dashboard within a few minutes, while Syncthing is running." -ForegroundColor Green
        Write-Host "  (A copy is here: $outFile)" -ForegroundColor DarkGray
    } else {
        $outFile = Join-Path (Join-Path $env:USERPROFILE 'Desktop') 'Retro Cloud report.txt'
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $outFile) | Out-Null
        [IO.File]::WriteAllText($outFile, $text, (New-Object Text.UTF8Encoding($false)))
        $sent = $false
        Write-Host '  This PC has no Retro Cloud ROMs folder, so it can''t be sent from here.' -ForegroundColor Yellow
        Write-Host "  It's saved on your Desktop as 'Retro Cloud report.txt': send that file to whoever runs your Retro Cloud." -ForegroundColor Yellow
    }
    Write-Host ''
    if ($Test) { @{ file = $outFile; sent = $sent } | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_REP_OUT -Encoding utf8 }
} catch {
    Write-Host "  Something went wrong: $($_.Exception.Message)" -ForegroundColor Yellow
    if ($Test) { @{ error = $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage } | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_REP_OUT -Encoding utf8 }
    exit 1
}
