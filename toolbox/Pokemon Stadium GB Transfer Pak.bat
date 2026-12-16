@echo off
:: Puts a Pokemon Game Boy game and its save from this PC into Project64's Transfer Pak, for Pokemon Stadium or Stadium 2
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_TP_TEST pause
exit /b
##PS##
# Retro Cloud: Pokemon Stadium GB Transfer Pak. Asks which Stadium (1 or 2), then which Game Boy game to put in the
# Transfer Pak (Stadium: Red, Blue, Yellow; Stadium 2: Gold, Silver, Crystal, Crystal Clear, Yellow, Blue, Red). It
# finds that game's ROM and its save on this PC (the Retro Cloud GB/GBC folders first, then VBA-M's save folder, then
# beside the ROM, then RetroArch's saves), and sets Project64 up:
#   - that Stadium's own Transfer Pak settings (Project64's built-in Transfer Pak: Tpak-ROM-dir / Tpak-Sav-dir in the
#     game's section of Config\Project64.cfg, and of Config\Project64.rdb.user for newer builds)
#   - controller 1's pak set to the Transfer Pak (N-Rage: PakType=3 with Raw Data off; Project64-Input: Plugin=4)
# Stadium reads and writes the save itself, so whatever's done in Stadium (Pokemon moved in its PC, say) goes into the
# game's real save, which Retro Cloud then syncs. The save is copied to %LOCALAPPDATA%\Retro Cloud\Transfer Pak backups
# first. A Project64 that's open is skipped (it writes its settings back when it closes). Settings files changed are
# backed up beside them. "Take the Transfer Pak out" puts controller 1 back on a Controller Pak.
#
# For checking it elsewhere: RC_TP_TEST=1, RC_TP_ROOTS (where Project64 and the ROMs are looked for), RC_TP_ST_HOME
# (Syncthing's settings folder), RC_TP_CHOICES (the answers, comma separated), RC_TP_REPORT (where the results go).
$ErrorActionPreference = 'Stop'
$Test = $env:RC_TP_TEST -eq '1'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Results = New-Object System.Collections.ArrayList
function Note($what, $result, $detail) { [void]$Results.Add([pscustomobject]@{ What = $what; Result = $result; Detail = $detail }) }
$Answers = New-Object System.Collections.Queue
if ($env:RC_TP_CHOICES) { foreach ($a in ($env:RC_TP_CHOICES -split ',')) { $Answers.Enqueue($a.Trim()) } }
function Ask($prompt) {
    if ($Test) { if ($Answers.Count) { return [string]$Answers.Dequeue() } else { throw 'No answer left (RC_TP_CHOICES).' } }
    return (Read-Host "  $prompt").Trim()
}

# ---------------------------------------------------------------- settings files (INI-style), as in the other Toolbox scripts

function Read-Ini($path) {
    $text = if (Test-Path -LiteralPath $path) { [IO.File]::ReadAllText($path) } else { '' }
    if ($text.Length -and [int]$text[0] -eq 0xFEFF) { $text = $text.Substring(1) }
    $nl = if ($text -match "`n" -and $text -notmatch "`r`n") { "`n" } else { "`r`n" }
    $list = New-Object 'System.Collections.Generic.List[string]'
    if ($text.Length) { foreach ($line in ($text -split "`r?`n")) { $list.Add($line) } }
    return [pscustomobject]@{ Path = $path; Lines = $list; Nl = $nl; Original = $text }
}
function Save-Ini($ini) {
    $text = ($ini.Lines -join $ini.Nl)
    if ($text -eq $ini.Original) { return $false }
    if (Test-Path -LiteralPath $ini.Path) { Copy-Item -LiteralPath $ini.Path -Destination "$($ini.Path).before-transfer-pak-$Stamp" -Force }
    [IO.File]::WriteAllText($ini.Path, $text, (New-Object Text.UTF8Encoding($false)))
    return $true
}
function Find-Section($ini, $name) {
    $L = $ini.Lines
    for ($i = 0; $i -lt $L.Count; $i++) {
        if ($L[$i].Trim() -eq "[$name]") {
            $end = $L.Count
            for ($j = $i + 1; $j -lt $L.Count; $j++) { if ($L[$j].TrimStart().StartsWith('[')) { $end = $j; break } }
            return , @($i, $end)
        }
    }
    return $null
}
function Ensure-Section($ini, $name) {
    $s = Find-Section $ini $name
    if ($s) { return , $s }
    $L = $ini.Lines
    while ($L.Count -and $L[$L.Count - 1].Trim() -eq '') { $L.RemoveAt($L.Count - 1) }
    if ($L.Count) { $L.Add('') }
    $L.Add("[$name]"); $L.Add('')
    return , @(($L.Count - 2), $L.Count)
}
function Key-Rx($key) { return '^\s*' + [regex]::Escape($key) + '\s*=\s*(.*)$' }
function Get-Value($ini, $section, $key) {
    $s = Find-Section $ini $section
    if (-not $s) { return $null }
    $rx = Key-Rx $key
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { return $Matches[1].Trim() } }
    return $null
}
function Set-Key($ini, $section, $key, $value) {
    $s = Ensure-Section $ini $section
    $rx = Key-Rx $key
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { $ini.Lines[$i] = "$key=$value"; return } }
    $e = $s[1]
    while ($e - 1 -gt $s[0] -and $ini.Lines[$e - 1].Trim() -eq '') { $e-- }
    $ini.Lines.Insert($e, "$key=$value")
}

# ---------------------------------------------------------------- the games

$Stadiums = @(
    [pscustomobject]@{ Name = 'Pokemon Stadium'; Code = 'PO'; Games = @('Red', 'Blue', 'Yellow') }
    [pscustomobject]@{ Name = 'Pokemon Stadium 2'; Code = 'P3'; Games = @('Gold', 'Silver', 'Crystal', 'Crystal Clear', 'Yellow', 'Blue', 'Red') }
)
# The Game Boy games by their cartridge's own title (Crystal Clear is a Crystal hack with Crystal's title: told apart by name).
function Gb-Game($title, $fileName) {
    switch -regex ($title) {
        '^POKEMON RED' { return 'Red' }
        '^POKEMON BLUE' { return 'Blue' }
        '^POKEMON YELLOW' { return 'Yellow' }
        '^POKEMON_GLD' { return 'Gold' }
        '^POKEMON_SLV' { return 'Silver' }
        '^PM_CRYSTAL' { if ($fileName -match '(?i)clear') { return 'Crystal Clear' } else { return 'Crystal' } }
    }
    return $null
}

function Read-Bytes($path, $count) {
    $fs = [IO.File]::OpenRead($path)
    try { $b = New-Object byte[] $count; $n = $fs.Read($b, 0, $count); if ($n -lt $count) { return $null }; return , $b } finally { $fs.Dispose() }
}
# An N64 ROM's header in its own (big-endian) byte order, whichever way round the file is.
function N64-Header($path) {
    $b = Read-Bytes $path 0x40
    if (-not $b) { return $null }
    $magic = '{0:X2}{1:X2}{2:X2}{3:X2}' -f $b[0], $b[1], $b[2], $b[3]
    $z = New-Object byte[] 0x40
    switch ($magic) {
        '80371240' { [Array]::Copy($b, $z, 0x40) }
        '37804012' { for ($i = 0; $i -lt 0x40; $i += 2) { $z[$i] = $b[$i + 1]; $z[$i + 1] = $b[$i] } }
        '40123780' { for ($i = 0; $i -lt 0x40; $i += 4) { $z[$i] = $b[$i + 3]; $z[$i + 1] = $b[$i + 2]; $z[$i + 2] = $b[$i + 1]; $z[$i + 3] = $b[$i] } }
        default { return $null }
    }
    $crc1 = '{0:X2}{1:X2}{2:X2}{3:X2}' -f $z[0x10], $z[0x11], $z[0x12], $z[0x13]
    $crc2 = '{0:X2}{1:X2}{2:X2}{3:X2}' -f $z[0x14], $z[0x15], $z[0x16], $z[0x17]
    return [pscustomobject]@{
        Name = ([Text.Encoding]::ASCII.GetString($z, 0x20, 20) -replace '[^\x20-\x7E]', '').Trim()
        Code = [Text.Encoding]::ASCII.GetString($z, 0x3B, 4)
        Country = [int]$z[0x3E]
        Ident = ('{0}-{1}-C:{2:X}' -f $crc1, $crc2, [int]$z[0x3E])   # Project64's name for the game in its settings
    }
}
function Gb-Header($path) {
    $b = Read-Bytes $path 0x150
    if (-not $b) { return $null }
    $ram = @{ 0 = 0; 1 = 2KB; 2 = 8KB; 3 = 32KB; 4 = 128KB; 5 = 64KB }[[int]$b[0x149]]
    return [pscustomobject]@{ Title = ([Text.Encoding]::ASCII.GetString($b, 0x134, 16) -replace '[^\x20-\x7E]', ' ').Trim(); Ram = $ram }
}

# ---------------------------------------------------------------- finding Project64, the ROMs and the saves

$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer',
    'textures', 'cheats', 'screenshots', '.stversions', 'steamapps')
$RomExts = @('.z64', '.n64', '.v64', '.gb', '.gbc')

function Find-StHome {
    if ($env:RC_TP_ST_HOME) { return $env:RC_TP_ST_HOME }
    if ($Test) { return $null }
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name like 'syncthing%'" -ErrorAction SilentlyContinue)) {
        $cl = [string]$p.CommandLine
        if ($cl -match '--?(?:home|config)[= ]"?([^"]+?)"?(?:\s+--|\s*$)') { if (Test-Path -LiteralPath (Join-Path $Matches[1] 'config.xml')) { return $Matches[1] } }
    }
    foreach ($c in @((Join-Path $env:LOCALAPPDATA 'Syncthing'), (Join-Path $env:LOCALAPPDATA 'Syncthing\home'), (Join-Path $env:APPDATA 'Syncthing'),
                     (Join-Path $env:LOCALAPPDATA 'SyncTrayzor'), (Join-Path $env:USERPROFILE '.config\syncthing'))) {
        if (Test-Path -LiteralPath (Join-Path $c 'config.xml')) { return $c }
    }
    return $null
}
# The Retro Cloud folders on this PC, from Syncthing's settings: the GB and GBC save folders, and the ROMs folder.
function Cloud-Folders {
    $out = @{ Saves = @(); Roms = @() }
    $h = Find-StHome
    if (-not $h) { return $out }
    try { [xml]$x = [IO.File]::ReadAllText((Join-Path $h 'config.xml')) } catch { return $out }
    foreach ($f in @($x.configuration.folder)) {
        if (-not $f) { continue }
        $id = [string]$f.id; $path = [string]$f.path
        if (-not $path) { continue }
        if (-not [IO.Path]::IsPathRooted($path)) { $path = Join-Path $env:USERPROFILE $path }
        if ($id -match '^gbc?-') { $out.Saves += $path }
        elseif ($id -like 'roms-*') { $out.Roms += $path }
    }
    return $out
}

# One walk over the places games and emulators usually are: Project64's exe, N64 ROMs, Game Boy ROMs.
function Find-Things($extraRoots) {
    $roots = @()
    if ($env:RC_TP_ROOTS) { $roots = @($env:RC_TP_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 6 } }) }
    else {
        foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $roots += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
        foreach ($p in @($env:USERPROFILE, $env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'),
                         (Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), [Environment]::GetFolderPath('MyDocuments'))) {
            if ($p) { $roots += @{ Path = $p; Depth = 5 } }
        }
    }
    foreach ($r in $extraRoots) { if ($r) { $roots = @(@{ Path = $r; Depth = 3 }) + $roots } }
    $found = @{ Project64 = @(); N64 = @(); GB = @(); RetroArch = @() }
    $seen = @{}
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root.Path)) { continue }
        $stack = New-Object System.Collections.Stack
        $stack.Push(@{ Dir = (New-Object IO.DirectoryInfo($root.Path)); Depth = 0 })
        while ($stack.Count) {
            $at = $stack.Pop()
            $k = $at.Dir.FullName.ToLowerInvariant()
            if ($seen.ContainsKey($k)) { continue }
            $seen[$k] = $true
            try { $files = $at.Dir.GetFiles() } catch { continue }
            foreach ($f in $files) {
                $n = $f.Name.ToLowerInvariant()
                if ($n -eq 'project64.exe') { $found.Project64 += $f.FullName; continue }
                if ($n -eq 'retroarch.exe') { $found.RetroArch += $f.FullName; continue }
                $ext = $f.Extension.ToLowerInvariant()
                if ($RomExts -notcontains $ext) { continue }
                if ($ext -in @('.gb', '.gbc')) {
                    if ($f.Length -lt 0x8000) { continue }
                    $h = Gb-Header $f.FullName
                    $g = if ($h) { Gb-Game $h.Title $f.Name } else { $null }
                    if ($g) { $found.GB += [pscustomobject]@{ Game = $g; Path = $f.FullName; Ram = $h.Ram } }
                } else {
                    $h = N64-Header $f.FullName
                    if ($h -and $h.Code.Length -eq 4 -and $h.Code[0] -eq 'N' -and ($Stadiums.Code -contains $h.Code.Substring(1, 2))) {
                        $found.N64 += [pscustomobject]@{ Code = $h.Code.Substring(1, 2); Path = $f.FullName; Header = $h }
                    }
                }
            }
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

# VBA-M's save folder (its BatteryDir), wherever its settings are.
function Vbam-SaveDirs {
    $dirs = @()
    foreach ($ini in @((Join-Path $env:LOCALAPPDATA 'visualboyadvance-m\vbam.ini'), (Join-Path $env:APPDATA 'visualboyadvance-m\vbam.ini'))) {
        if (-not (Test-Path -LiteralPath $ini)) { continue }
        $v = Get-Value (Read-Ini $ini) 'General' 'BatteryDir'
        if ($v) { $dirs += $v }
    }
    return $dirs
}
function Name-Key($s) { return ($s.ToLowerInvariant() -replace '[^a-z0-9]', '') }
# The game's save: the same name as its ROM (.sav, then .srm), in the places it's most likely to be the one in use.
function Find-Save($rom, $cloudSaves, $raExes) {
    $base = [IO.Path]::GetFileNameWithoutExtension($rom.Path)
    $places = @()
    foreach ($d in $cloudSaves) { $places += [pscustomobject]@{ Dir = $d; Where = 'in Retro Cloud' } }
    foreach ($d in (Vbam-SaveDirs)) { $places += [pscustomobject]@{ Dir = $d; Where = 'in VBA-M''s save folder' } }
    $places += [pscustomobject]@{ Dir = (Split-Path -Parent $rom.Path); Where = 'beside the game' }
    foreach ($ra in $raExes) { $places += [pscustomobject]@{ Dir = (Join-Path (Split-Path -Parent $ra) 'saves'); Where = 'in RetroArch''s saves' } }
    $all = @()
    foreach ($p in $places) {
        if (-not $p.Dir -or -not (Test-Path -LiteralPath $p.Dir)) { continue }
        foreach ($ext in @('.sav', '.srm')) {
            $hit = Join-Path $p.Dir ($base + $ext)
            if (-not (Test-Path -LiteralPath $hit)) {   # a save named a little differently (punctuation, case)
                $hit = @(Get-ChildItem -LiteralPath $p.Dir -Filter "*$ext" -File -ErrorAction SilentlyContinue |
                    Where-Object { (Name-Key $_.BaseName) -eq (Name-Key $base) } | ForEach-Object { $_.FullName })[0]
            }
            if ($hit -and (Test-Path -LiteralPath $hit)) {
                $fi = Get-Item -LiteralPath $hit
                if ($all.Path -notcontains $fi.FullName) { $all += [pscustomobject]@{ Path = $fi.FullName; Where = $p.Where; Size = $fi.Length; When = $fi.LastWriteTime } }
            }
        }
    }
    # The first one big enough to be this game's save (an empty or wrong-sized file isn't).
    $good = @($all | Where-Object { $_.Size -ge $rom.Ram })
    return [pscustomobject]@{ Save = $(if ($good.Count) { $good[0] } else { $null }); All = $all }
}

function Is-Running($names) {
    if ($Test) { return @() }
    return @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $names -contains $_.ProcessName.ToLowerInvariant() } | ForEach-Object { $_.ProcessName } | Select-Object -Unique)
}
function Pj64-Open($exe) {
    if ($Test) { return $false }
    foreach ($p in (Get-Process -Name 'Project64' -ErrorAction SilentlyContinue)) { try { if ($p.Path -ieq $exe) { return $true } } catch { } }
    return $false
}

# ---------------------------------------------------------------- setting Project64 up

# Controller 1's pak, in whichever controller plugin Project64 uses. $transfer: Transfer Pak, else a Controller Pak.
function Set-Pak($dir, $cfg, $transfer) {
    $dll = Get-Value $cfg 'Plugin' 'Controller Dll'
    if ($dll -like '*NRage*') {
        $nr = Read-Ini (Join-Path $dir 'Config\NRage.ini')
        Set-Key $nr 'Controller 1' 'Plugged' '1'
        Set-Key $nr 'Controller 1' 'PakType' $(if ($transfer) { '3' } else { '1' })
        if ($transfer) { Set-Key $nr 'Controller 1' 'RawData' '0' }   # Project64's own Transfer Pak (it reads the save as VBA-M writes it)
        [void](Save-Ini $nr)
        return 'N-Rage'
    }
    if (-not $dll -or $dll -like '*Project64-Input*') {
        Set-Key $cfg 'Input-Controller 1' 'Present' '1'
        Set-Key $cfg 'Input-Controller 1' 'Plugin' $(if ($transfer) { '4' } else { '2' })
        return 'Project64-Input'
    }
    return $null
}

# The game's name in Project64's settings: its ROM's CRCs, unless its database knows it by another one.
function Game-Ident($dir, $header) {
    $rdb = Join-Path $dir 'Config\Project64.rdb'
    if (Test-Path -LiteralPath $rdb) {
        $db = Read-Ini $rdb
        if (-not (Find-Section $db $header.Ident)) {
            $alt = Get-Value $db ('{0}-C:{1:X}' -f $header.Name.ToUpperInvariant(), $header.Country) 'Alt Identifier'
            if ($alt) { return $alt }
        }
    }
    return $header.Ident
}

function Put-In($exe, $st, $stadium, $rom, $save) {
    $dir = Split-Path -Parent $exe
    if (Pj64-Open $exe) { Note 'Project64' 'Skipped' "It's open ($exe): close it and run this again (it writes its settings back when it closes)."; return }
    $cfgPath = Join-Path $dir 'Config\Project64.cfg'
    if (-not (Test-Path -LiteralPath $cfgPath)) { Note 'Project64' 'Skipped' "Open Project64 once and close it, then run this again ($dir hasn't made its settings yet)."; return }
    $cfg = Read-Ini $cfgPath
    $plugin = Set-Pak $dir $cfg $true
    if (-not $plugin) {
        Note 'Project64' 'Needs you' "Its controller plugin ($(Get-Value $cfg 'Plugin' 'Controller Dll')) isn't one this knows: in Project64, Options > Configure Controller Plugin, set Controller 1's pak to Transfer Pak."
    }
    if (($rom.Path + $save.Path) -match '[^ -]') {
        Note 'Project64' 'Needs you' "A folder or file name here has letters Project64 may not open (accents, say): if Stadium says there's no Game Boy game, rename it to plain letters and run this again ($($rom.Path); $($save.Path))."
    }
    $ident = Game-Ident $dir $stadium.Header
    Set-Key $cfg $ident 'Tpak-ROM-dir' $rom.Path
    Set-Key $cfg $ident 'Tpak-Sav-dir' $save.Path
    [void](Save-Ini $cfg)
    $user = Read-Ini (Join-Path $dir 'Config\Project64.rdb.user')   # where newer Project64 builds keep a game's own settings
    Set-Key $user $ident 'Tpak-ROM-dir' $rom.Path
    Set-Key $user $ident 'Tpak-Sav-dir' $save.Path
    [void](Save-Ini $user)
    if ($plugin) {
        Note 'Project64' 'Set up' "$($st.Name) ($(Split-Path -Leaf $stadium.Path)) has Pokemon $($rom.Game) in its Transfer Pak, on controller 1 ($plugin; $dir)."
    }
}

function Take-Out($exe) {
    $dir = Split-Path -Parent $exe
    if (Pj64-Open $exe) { Note 'Project64' 'Skipped' "It's open ($exe): close it and run this again."; return }
    $cfgPath = Join-Path $dir 'Config\Project64.cfg'
    if (-not (Test-Path -LiteralPath $cfgPath)) { Note 'Project64' 'Nothing to do' "No settings yet ($dir)."; return }
    $cfg = Read-Ini $cfgPath
    $plugin = Set-Pak $dir $cfg $false
    [void](Save-Ini $cfg)
    if ($plugin) { Note 'Project64' 'Done' "Controller 1 has a Controller Pak again ($plugin; $dir). The Stadium games keep their Transfer Pak game for next time." }
    else { Note 'Project64' 'Needs you' 'Its controller plugin isn''t one this knows: set Controller 1''s pak back to Controller Pak (Memory Pak) in Project64.' }
}

function Pick($prompt, $count) {
    while ($true) {
        $a = Ask $prompt
        $n = 0
        if ([int]::TryParse($a, [ref]$n) -and $n -ge 1 -and $n -le $count) { return $n }
        if ($Test) { throw "Not a choice: $a" }
        Write-Host "  Type a number from 1 to $count." -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- run

try {
    Write-Host ''
    Write-Host '  Retro Cloud: Pokemon Stadium GB Transfer Pak' -ForegroundColor Cyan
    Write-Host '  Puts one of your Pokemon Game Boy games, with your save, into Project64''s Transfer Pak.'
    Write-Host '  Close Project64 and your Game Boy emulator first.'
    Write-Host ''
    Write-Host '  1  Pokemon Stadium'
    Write-Host '  2  Pokemon Stadium 2'
    Write-Host '  3  Take the Transfer Pak out (controller 1 back to a Controller Pak)'
    Write-Host ''
    $which = Pick 'Which one? (1, 2 or 3)' 3
    Write-Host ''
    Write-Host '  Looking for Project64, the games and the saves on this PC (this takes a moment)...'
    $cloud = Cloud-Folders
    $found = Find-Things $cloud.Roms
    $pj64 = @($found.Project64 | Select-Object -Unique)
    if (-not $pj64.Count) { throw 'Project64 isn''t on this PC (looked on every drive). Install it (pj64-emu.com), open it once and close it, then run this again.' }

    if ($which -eq 3) {
        foreach ($exe in $pj64) { Take-Out $exe }
    } else {
        $st = $Stadiums[$which - 1]
        $n64 = @($found.N64 | Where-Object { $_.Code -eq $st.Code })
        if (-not $n64.Count) { throw "$($st.Name) isn't on this PC (no .z64, .n64 or .v64 of it found). Put it in your Retro Cloud ROMs folder (N64), then run this again." }
        $stRom = $n64[0]
        if ($n64.Count -gt 1) {
            Write-Host ''
            Write-Host "  Which $($st.Name)?"
            for ($i = 0; $i -lt $n64.Count; $i++) { Write-Host ("  {0}  {1}" -f ($i + 1), $n64[$i].Path) }
            $stRom = $n64[(Pick "Which one? (1 to $($n64.Count))" $n64.Count) - 1]
        }
        # Every copy of each game this Stadium takes, with whether its save is here.
        $rows = @()
        foreach ($g in $st.Games) {
            $roms = @($found.GB | Where-Object { $_.Game -eq $g } | Sort-Object Path -Unique)
            if (-not $roms.Count) { $rows += [pscustomobject]@{ Game = $g; Rom = $null; Save = $null; All = @() }; continue }
            foreach ($r in $roms) { $s = Find-Save $r $cloud.Saves $found.RetroArch; $rows += [pscustomobject]@{ Game = $g; Rom = $r; Save = $s.Save; All = $s.All } }
        }
        Write-Host ''
        Write-Host "  Which game goes in $($st.Name)'s Transfer Pak?"
        for ($i = 0; $i -lt $rows.Count; $i++) {
            $r = $rows[$i]
            $state = if (-not $r.Rom) { 'not on this PC (no ROM found)' }
                     elseif (-not $r.Save) { "no save found ($(Split-Path -Leaf $r.Rom.Path))" }
                     else { "save from $($r.Save.When.ToString('d MMM yyyy h:mm tt')) $($r.Save.Where) ($(Split-Path -Leaf $r.Rom.Path))" }
            $colour = if ($r.Save) { 'Green' } else { 'DarkGray' }
            if ($r.Game -eq 'Crystal Clear' -and $r.Save) { $state += ' - a ROM hack: the Game Boy Tower won''t play it' }
            Write-Host ("  {0,-2} Pokemon {1,-14} {2}" -f ($i + 1), $r.Game, $state) -ForegroundColor $colour
        }
        Write-Host ''
        $pick = $rows[(Pick "Which one? (1 to $($rows.Count))" $rows.Count) - 1]
        if (-not $pick.Rom) {
            throw "Pokemon $($pick.Game) isn't on this PC: no ROM of it was found. Put it in your Retro Cloud ROMs folder (GB or GBC), play it once and save, then run this again."
        }
        if (-not $pick.Save) {
            $why = if ($pick.All.Count) { " (only $(($pick.All | ForEach-Object { "$($_.Path), $($_.Size) bytes" }) -join '; '): too small to be its save)" } else { '' }
            throw "Pokemon $($pick.Game) has no save on this PC$why. Play it and save in the game first (in VBA-M, with Retro Cloud set up), then run this again."
        }
        $busy = Is-Running @('visualboyadvance-m', 'vbam', 'mgba', 'retroarch')
        if ($busy.Count) { Note 'Game Boy emulator' 'Needs you' "$($busy -join ', ') is open: close it before playing Stadium, or the two will overwrite each other's save." }
        $bdir = Join-Path $env:LOCALAPPDATA 'Retro Cloud\Transfer Pak backups'
        New-Item -ItemType Directory -Force -Path $bdir | Out-Null
        $bk = Join-Path $bdir ("{0}.{1}{2}" -f [IO.Path]::GetFileNameWithoutExtension($pick.Save.Path), $Stamp, [IO.Path]::GetExtension($pick.Save.Path))
        Copy-Item -LiteralPath $pick.Save.Path -Destination $bk
        Note "Pokemon $($pick.Game) save" 'Backed up' "Copied to $bk before Stadium uses it."
        foreach ($exe in $pj64) { Put-In $exe $st $stRom $pick.Rom $pick.Save }
        if (@($Results | Where-Object { $_.Result -eq 'Set up' }).Count) {
            $tower = if ($pick.Game -eq 'Crystal Clear') { 'its Pokemon Lab now sees' } else { 'its Game Boy Tower and Pokemon Lab now see' }
            Note 'Next' 'Play' "Open $($st.Name) in Project64: $tower Pokemon $($pick.Game) ($($pick.Save.Path)). What you change there goes into that save. Other games on controller 1 have no Controller Pak until you run this again and pick 3."
        }
    }
    Write-Host ''
    foreach ($r in $Results) {
        $colour = switch ($r.Result) { 'Set up' { 'Green' } 'Done' { 'Green' } 'Backed up' { 'Gray' } 'Play' { 'Cyan' } default { 'Yellow' } }
        Write-Host ('  {0,-24} {1,-11} {2}' -f $r.What, $r.Result, $r.Detail) -ForegroundColor $colour
    }
    Write-Host ''; Write-Host '  Done.' -ForegroundColor Cyan; Write-Host ''
    if ($Test) { $Results | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath $env:RC_TP_REPORT -Encoding utf8 }
} catch {
    Write-Host ''
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Yellow
    if ($Test) { @([pscustomobject]@{ What = 'run'; Result = 'Stopped'; Detail = $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage }) | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_TP_REPORT -Encoding utf8 }
    exit 1
}
