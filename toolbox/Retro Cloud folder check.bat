@echo off
:: Checks this PC's Syncthing and fixes its Retro Cloud folders: adds any not set up yet, re-shares, unpauses, repairs
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -STA -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_FIX_TEST pause
exit /b
##PS##
# Retro Cloud folder check: run on someone's PC to make its Syncthing match what Retro Cloud (the hub) shares with it.
#   - Retro Cloud waiting to be accepted as a device: accepted.
#   - a Retro Cloud folder offered but never added, or once ignored: added, pointed at the emulator's own save folder
#     where one is found on this PC (the 3DS folder on Azahar's sdmc folder, GameCube on Dolphin's GC folder...), else at
#     a new folder to point the emulator at. Nothing is added before the person has seen (and can change) each place.
#   - every Retro Cloud folder already added: shared with Retro Cloud, not paused, synced both ways, its folder still
#     there, its marker in place, no errors. What's safe is fixed; the rest is explained.
#   - never two folders on one place, nor a save folder and the Retro Cloud ROMs folder one inside the other: one found
#     is explained, and none is made. (VBA-M, mGBA and RetroArch keep GB, GBC and GBA saves in one folder: only one of
#     those consoles' folders can go there, the others are explained.)
# Only Syncthing's own settings are changed, through Syncthing itself. No save file is touched.
#
# For checking it elsewhere: RC_FIX_TEST=1 asks nothing (each suggestion is taken), RC_FIX_ST_HOME is Syncthing's
# settings folder, RC_FIX_HUB the hub's device id, RC_FIX_ROOTS / RC_FIX_DOCS where emulators are looked for,
# RC_FIX_TEST_PENDING offered folders (JSON, as Syncthing lists them), RC_FIX_REPORT where the results go.
$ErrorActionPreference = 'Stop'
$Test = $env:RC_FIX_TEST -eq '1'
$Hub = if ($env:RC_FIX_HUB) { $env:RC_FIX_HUB } else { '__RC_HUB_ID__' }   # this hub's Syncthing device ID: filled in as the dashboard sends the script
$Docs = if ($env:RC_FIX_DOCS) { $env:RC_FIX_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$Results = New-Object System.Collections.ArrayList

# PCs the admin knows something more about: said first, in plain words, when that PC runs this. Keyed by the PC's
# Syncthing device ID, e.g.
#   'AAAAAAA-...' = @{ Name = "Sam's PC"; Folder = '3ds-citra@sam'; Note = "Sam's 3DS saves haven't been syncing: ..." }
$KnownPcs = @{}

function Note($what, $result, $detail) { [void]$Results.Add([pscustomobject]@{ What = $what; Result = $result; Detail = $detail }) }

# ---------------------------------------------------------------- Syncthing on this PC

function Find-StHome {
    if ($env:RC_FIX_ST_HOME) { return $env:RC_FIX_ST_HOME }
    # The running Syncthing says where its settings are (--home / --config), whoever installed it and however.
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name like 'syncthing%'" -ErrorAction SilentlyContinue)) {
        $cl = [string]$p.CommandLine
        if ($p.ExecutablePath) { $script:StExeDir = Split-Path -Parent $p.ExecutablePath }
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
    $addr = [string]$gui.address
    $addr = $addr -replace '^0\.0\.0\.0', '127.0.0.1' -replace '^\[::\]', '127.0.0.1'
    $tls = [string]$gui.tls -eq 'true'
    if ($tls) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        [Net.ServicePointManager]::ServerCertificateValidationCallback = { $true }   # Syncthing's own certificate, on this PC
    }
    $script:Base = $(if ($tls) { 'https://' } else { 'http://' }) + $addr
    $script:Key = [string]$gui.apikey
}

function St($method, $path, $body = $null) {
    $p = @{ Method = $method; Uri = "$script:Base$path"; Headers = @{ 'X-API-Key' = $script:Key }; UseBasicParsing = $true; TimeoutSec = 30 }
    if ($null -ne $body) { $p.Body = [Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Depth 20 -Compress)); $p.ContentType = 'application/json' }
    $r = Invoke-RestMethod @p
    return $r   # a list comes back as one item in Windows PowerShell 5.1: returned from a variable, it's handed on item by item
}

# ---------------------------------------------------------------- where each console's saves live on this PC

$ExeNames = [ordered]@{
    'retroarch.exe' = 'RetroArch'; 'duckstation*.exe' = 'DuckStation'; 'pcsx2*.exe' = 'PCSX2'; 'ppssppwindows*.exe' = 'PPSSPP'
    'project64.exe' = 'Project64'; 'azahar.exe' = 'Azahar'; 'citra-qt.exe' = 'Citra'; 'dolphin.exe' = 'Dolphin'; 'cemu.exe' = 'Cemu'
    'ryujinx.exe' = 'Ryujinx'; 'xenia.exe' = 'Xenia'; 'xenia_canary.exe' = 'Xenia'
    'visualboyadvance-m.exe' = 'VBA-M'; 'melonds.exe' = 'melonDS'; 'mgba.exe' = 'mGBA'
}
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer')

function Find-Emulators {
    $roots = @()
    if ($env:RC_FIX_ROOTS) { $roots = @($env:RC_FIX_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 5 } }) }
    else {
        foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $roots += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
        foreach ($p in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'), (Join-Path $env:USERPROFILE 'scoop\apps'),
                         (Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), $Docs)) { if ($p) { $roots += @{ Path = $p; Depth = 5 } } }
    }
    $found = @{}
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
            try { $files = $at.Dir.GetFiles('*.exe') } catch { continue }
            foreach ($f in $files) { foreach ($pat in $ExeNames.Keys) { if ($f.Name -like $pat) {
                $emu = $ExeNames[$pat]; if (-not $found.ContainsKey($emu)) { $found[$emu] = @() }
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

function Exes($emu) { if ($script:Found.ContainsKey($emu)) { return @($script:Found[$emu]) } else { return @() } }
function Dirs-Of($emu) { return @(Exes $emu | ForEach-Object { Split-Path -Parent $_ }) }

# Each place an emulator keeps a console's saves, best first (the ones that exist on this PC come first).
function Save-Places($platform) {
    $p = @()
    switch -Regex ($platform) {
        '^3ds' {
            foreach ($d in (Dirs-Of 'Azahar')) { if (Test-Path -LiteralPath (Join-Path $d 'user')) { $p += Join-Path $d 'user\sdmc' } }
            $p += (Join-Path $env:APPDATA 'Azahar\sdmc')
            foreach ($d in (Dirs-Of 'Citra')) { if (Test-Path -LiteralPath (Join-Path $d 'user')) { $p += Join-Path $d 'user\sdmc' } }
            $p += (Join-Path $env:APPDATA 'Citra\sdmc'); $p += (Join-Path $env:APPDATA 'Lime3DS\sdmc')
        }
        '^(gc|wii)-' {
            $sub = if ($platform -like 'gc*') { 'GC' } else { 'Wii' }
            foreach ($d in (Dirs-Of 'Dolphin')) { if (Test-Path -LiteralPath (Join-Path $d 'portable.txt')) { $p += Join-Path $d "User\$sub" } }
            $p += (Join-Path $Docs "Dolphin Emulator\$sub"); $p += (Join-Path $env:APPDATA "Dolphin Emulator\$sub")
        }
        '^switch' {
            foreach ($d in (Dirs-Of 'Ryujinx')) { $p += Join-Path $d 'portable\bis\user' }
            $p += (Join-Path $env:APPDATA 'Ryujinx\bis\user')
        }
        '^ps1' {
            foreach ($d in (Dirs-Of 'DuckStation')) { if ((Test-Path -LiteralPath (Join-Path $d 'portable.txt')) -or (Test-Path -LiteralPath (Join-Path $d 'settings.ini'))) { $p += Join-Path $d 'memcards' } }
            $p += (Join-Path $Docs 'DuckStation\memcards'); $p += (Join-Path $env:LOCALAPPDATA 'DuckStation\memcards')
        }
        '^ps2' {
            foreach ($d in (Dirs-Of 'PCSX2')) { if ((Test-Path -LiteralPath (Join-Path $d 'portable.ini')) -or (Test-Path -LiteralPath (Join-Path $d 'portable.txt'))) { $p += Join-Path $d 'memcards' } }
            $p += (Join-Path $Docs 'PCSX2\memcards')
        }
        '^wiiu' {
            foreach ($d in (Dirs-Of 'Cemu')) {
                $cfg = if (Test-Path -LiteralPath (Join-Path $d 'portable')) { Join-Path $d 'portable' } else { $d }
                $sx = Join-Path $cfg 'settings.xml'
                if (Test-Path -LiteralPath $sx) { try { $m = ([xml][IO.File]::ReadAllText($sx)).content.mlc_path; if ($m) { $p += Join-Path $m 'usr\save' } } catch { } }
                $p += Join-Path $cfg 'mlc01\usr\save'
            }
            $p += (Join-Path $env:APPDATA 'Cemu\mlc01\usr\save')
        }
        '^psp' {
            foreach ($d in (Dirs-Of 'PPSSPP')) { $p += Join-Path $d 'memstick\PSP\SAVEDATA' }
            $p += (Join-Path $Docs 'PPSSPP\PSP\SAVEDATA')
        }
        '^x360' {
            foreach ($d in (Dirs-Of 'Xenia')) { if (Test-Path -LiteralPath (Join-Path $d 'portable.txt')) { $p += Join-Path $d 'content' } }
            $p += (Join-Path $Docs 'Xenia\content')
        }
        '^n64' { foreach ($d in (Dirs-Of 'Project64')) { $p += Join-Path $d 'Save' } }
        '^(nes|snes|sms|gg|md)-' { foreach ($d in (Dirs-Of 'RetroArch')) { $p += Join-Path $d 'saves' } }
        '^(gb|gbc|gba)-' {
            # VBA-M only has a save folder when one is set (else it saves beside each game); mGBA is given a Saves folder
            # beside it when it has none.
            foreach ($d in (Dirs-Of 'VBA-M')) { $b = Emu-SaveDir 'VBA-M' $d; if ($b) { $p += $b } }
            foreach ($d in (Dirs-Of 'mGBA')) { $b = Emu-SaveDir 'mGBA' $d; $p += $(if ($b) { $b } else { Join-Path $d 'Saves' }) }
            foreach ($d in (Dirs-Of 'RetroArch')) { $p += Join-Path $d 'saves' }
        }
    }
    return @($p | Where-Object { $_ } | Select-Object -Unique)
}

# What to tell the person about a console's folder: where its saves go, and what to do when it's a new folder.
$Hints = [ordered]@{
    '^3ds' = "3DS: Azahar keeps its saves in its sdmc folder (Azahar: File > Open Azahar Folder > sdmc)."
    '^gc' = 'GameCube: Dolphin''s GC folder (Dolphin: File > Open User Folder > GC).'
    '^wii-' = 'Wii: Dolphin''s Wii folder (Dolphin: File > Open User Folder > Wii).'
    '^switch' = 'Switch: Ryujinx''s bis\user folder (Ryujinx: File > Open Ryujinx Folder > bis > user).'
    '^ps1' = 'PS1: DuckStation''s memcards folder (DuckStation: Settings > Memory Cards).'
    '^ps2' = 'PS2: PCSX2''s memcards folder (PCSX2: Settings > Memory Cards).'
    '^wiiu' = 'Wii U: Cemu''s mlc01\usr\save folder.'
    '^psp' = 'PSP: PPSSPP''s PSP\SAVEDATA folder.'
    '^x360' = 'Xbox 360: Xenia''s content folder.'
    '^n64' = 'N64: Project64''s Save folder.'
    '^(nes|snes|sms|gg|md)-' = 'RetroArch''s saves folder.'
    '^(gb|gbc|gba)-' = 'Game Boy: then set the emulator''s save folder to this one (mGBA: Tools > Settings > Paths > Save games; VBA-M: Options > Game Boy Advance > Configure > Save folder).'
    '^ds-' = 'DS: then set melonDS''s save folder to this one (melonDS: Config > Path settings > Save files).'
    '^roms-' = 'Your Retro Cloud ROMs folder: games sent from the dashboard arrive here.'
}
function Hint($platform) { foreach ($k in $Hints.Keys) { if ($platform -match $k) { return $Hints[$k] } }; return '' }

# The emulators that keep a console's saves in a folder of their own (where the Retro Cloud folder must go).
function Emus-For($platform) {
    switch -Regex ($platform) {
        '^3ds' { return @('Azahar', 'Citra') } '^(gc|wii-)' { return @('Dolphin') } '^switch' { return @('Ryujinx') }
        '^ps1' { return @('DuckStation') } '^ps2' { return @('PCSX2') } '^wiiu' { return @('Cemu') } '^psp' { return @('PPSSPP') }
        '^x360' { return @('Xenia') } '^n64' { return @('Project64') } '^(nes|snes|sms|gg|md)-' { return @('RetroArch') }
        '^(gba|gb|gbc)-' { return @('VBA-M', 'mGBA', 'RetroArch') } '^ds-' { return @('melonDS') }
    }
    return @()
}
function Emus-Here($platform) { return @(Emus-For $platform | Where-Object { (Exes $_).Count }) }

# A place holds this console's saves (the 3DS: its "Nintendo 3DS" folder; anything else: any file in it).
function Has-Saves($place, $platform) {
    if (-not (Test-Path -LiteralPath $place)) { return $false }
    if ($platform -like '3ds*') { return (Test-Path -LiteralPath (Join-Path $place 'Nintendo 3DS')) }
    return [bool](Get-ChildItem -LiteralPath $place -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -notlike '.st*' } | Select-Object -First 1)
}

# Files in a folder apart from Syncthing's own (stops at the first).
function Has-Files($path) {
    return [bool](Get-ChildItem -LiteralPath $path -Recurse -File -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\\.st(folder|versions|ignore)(\\|$)' -and $_.Name -notlike '.st*' -and $_.Name -notlike '~syncthing~*' } | Select-Object -First 1)
}

# ---------------------------------------------------------------- folders Syncthing made by itself (Auto Accept)

# A folder path with no drive ("gba-mgba sam"): Syncthing put it beside where it was started. Where that really is.
function Abs-Path($p) {
    if ([IO.Path]::IsPathRooted($p)) { return $p }
    foreach ($c in @($env:USERPROFILE, $script:StExeDir, $script:StHome, (Join-Path $env:WINDIR 'System32'), (Get-Location).Path)) {
        if ($c) { $full = Join-Path $c $p; if (Test-Path -LiteralPath $full) { return $full } }
    }
    return $null
}

# ---------------------------------------------------------------- places already used (never two folders on one)

function Norm($p) { if (-not $p) { return $null }; try { return [IO.Path]::GetFullPath($p).TrimEnd('\').ToLowerInvariant() } catch { return $null } }
# $a is $b, or somewhere inside it.
function Inside($a, $b) {
    $x = Norm $a; $y = Norm $b
    if (-not $x -or -not $y) { return $false }
    return ($x -eq $y) -or $x.StartsWith($y + '\')
}
function At($f) { if ([IO.Path]::IsPathRooted($f.path)) { return $f.path } else { return (Abs-Path $f.path) } }

# Which Syncthing folder is on each place on this PC (and, while this runs, each place already promised to a folder).
function Set-Places($folders) {
    $script:Places = @{}
    foreach ($f in $folders) {
        $k = Norm (At $f)
        if ($k) { $script:Places[$k] = @{ Id = [string]$f.id; Label = $(if ($f.label) { [string]$f.label } else { [string]$f.id }) } }
    }
}
function Promise($path, $id, $label) { $k = Norm $path; if ($k -and -not $script:Places.ContainsKey($k)) { $script:Places[$k] = @{ Id = $id; Label = $label } } }
# Another folder on this place ($null: none, or only this one).
function Taken-By($path, $id) {
    $k = Norm $path
    if (-not $k -or -not $script:Places -or -not $script:Places.ContainsKey($k)) { return $null }
    $t = $script:Places[$k]
    if ($t.Id -eq $id) { return $null }
    return $t
}

# Why a folder can't go on a place: another Syncthing folder is there (two on one place fight over the same files), or
# it's the Retro Cloud ROMs folder and a save folder one inside the other (games would be sent into the saves and saves
# into the games). $null: it can go there.
function Clash-With($path, $id) {
    $k = Norm $path
    if (-not $k -or -not $script:Places) { return $null }
    foreach ($p in @($script:Places.Keys)) {
        $t = $script:Places[$p]
        if ($t.Id -eq $id) { continue }
        if ($p -eq $k) { return "Another Syncthing folder ($($t.Label)) is already on $path, and two folders can't share one place. Not set up there: ask your Retro Cloud admin where it should go." }
        $roms = ($id -like 'roms-*') -ne ($t.Id -like 'roms-*')
        if ($roms -and ((Inside $k $p) -or (Inside $p $k))) {
            $r = if ($id -like 'roms-*') { $path } else { $p }
            return "It would be inside your Retro Cloud ROMs folder or hold it ($r), so Syncthing would send games into the saves and saves into the games. Not set up there: ask your Retro Cloud admin where it should go."
        }
    }
    return $null
}

# GBA first, then GBC, then GB, then the rest: when they'd share an emulator's one save folder, GBA keeps it.
function GameBoy-First($items) {
    $rank = @{ 'gba' = 0; 'gbc' = 1; 'gb' = 2 }
    return @(0..3 | ForEach-Object { $r = $_; $items | Where-Object { $c = (([string]$_.Id) -split '-')[0]; $(if ($rank.ContainsKey($c)) { $rank[$c] } else { 3 }) -eq $r } })
}

# Where GB, GBC or GBA saves go: VBA-M (its save folder, or the Saves folder beside it that GBA has always had), else
# mGBA (its save folder, or a Saves folder beside it), else RetroArch's saves folder. Each of them keeps all three
# consoles' saves in one folder, so only one Retro Cloud folder can be there: Taken says which one already is.
function GameBoy-Home($platform, $id) {
    foreach ($emu in @('VBA-M', 'mGBA')) {
        $d = @(Dirs-Of $emu)[0]
        if (-not $d) { continue }
        $now = Emu-SaveDir $emu $d
        $place = if ($emu -eq 'VBA-M' -and $platform -like 'gba-*') { Join-Path $d 'Saves' } elseif ($now) { $now } else { Join-Path $d 'Saves' }
        foreach ($p in @($now, $place)) { if ($p) { $t = Taken-By $p $id; if ($t) { return @{ Taken = $t; Emu = $emu; Place = $p } } } }
        return @{ Path = $place; Set = $emu; Dir = $d }
    }
    $r = @(Dirs-Of 'RetroArch')[0]
    if ($r) {
        $p = Join-Path $r 'saves'
        $t = Taken-By $p $id
        if ($t) { return @{ Taken = $t; Emu = 'RetroArch'; Place = $p } }
        return @{ Path = $p }
    }
    return $null
}

# Where a console's Retro Cloud folder goes on this PC: the emulator's own save folder; for the emulators that save
# beside the games (VBA-M, mGBA, melonDS), a Saves folder beside the emulator, which it's then told to use; else a folder
# of its own under Retro Cloud. Set: the emulator whose save-folder setting must point at it. Why: the emulator's save
# folder is another Retro Cloud folder's already (GB, GBC and GBA share one), so this one can't go there.
function Home-For($platform, $label, $id = $null) {
    $safe = ($label -replace '[\\/:*?"<>|]', '-').Trim()
    if (-not $safe) { $safe = $platform }
    switch -Regex ($platform) {
        '^(gb|gbc|gba)-' {
            $g = GameBoy-Home $platform $id
            if ($g -and $g.Taken) {
                $all = if ($g.Emu -eq 'RetroArch') { 'every console''s saves' } else { 'Game Boy, Game Boy Color and GBA saves' }
                return @{ Path = (Join-Path $env:USERPROFILE "Retro Cloud\$safe"); Why = "$($g.Emu) keeps $all in one folder ($($g.Place)), which your $($g.Taken.Label) folder already uses. Two Retro Cloud folders can't share one place, so this one isn't put there: ask your Retro Cloud admin if you play these games on this PC." }
            }
            if ($g -and $g.Set) { return @{ Path = $g.Path; Set = $g.Set; Dir = $g.Dir } }
            if ($g) { return @{ Path = $g.Path } }
        }
        '^ds-' { $m = @(Dirs-Of 'melonDS')[0]; if ($m) { return @{ Path = (Join-Path $m 'Saves'); Set = 'melonDS'; Dir = $m } } }
        '^roms-' { return @{ Path = (Join-Path $env:USERPROFILE 'Retro Cloud ROMs') } }
    }
    if ((Emus-Here $platform).Count) {
        $places = @(Save-Places $platform)
        $pick = @($places | Where-Object { Test-Path -LiteralPath $_ })[0]
        if (-not $pick) { $pick = @($places | Where-Object { Test-Path -LiteralPath (Split-Path -Parent $_) })[0] }
        if ($pick) { return @{ Path = $pick } }
    }
    return @{ Path = (Join-Path $env:USERPROFILE "Retro Cloud\$safe") }
}

# A game's name with the bits that differ between a save and its ROM taken out: "Pokemon Fire Red" and
# "Pokemon - FireRed Version (USA, Europe) (Rev 1)" are both "firered".
function Name-Key($name) {
    $s = $name.ToLowerInvariant().Normalize([Text.NormalizationForm]::FormD) -replace '\p{Mn}', ''
    $s = $s -replace '\([^)]*\)|\[[^\]]*\]', ' ' -replace '^\s*\d+\s*-\s*', ' ' -replace '[^a-z0-9 ]', ' '
    $s = $s -replace '\b(pokemon|version|the|edition)\b', ' '
    return ($s -replace '\s+', '')
}

# The emulator loads a save named exactly as its game: a save named otherwise ("Pokemon Fire Red.sav") is renamed to
# its game's name when exactly one game here matches it (and that game has no save yet). Its .srm twin (the hub's
# copy for other emulators) goes with the old name; the hub makes a new one. Returns what was renamed.
function Rename-To-Roms($dir, $platform) {
    $exts = switch -Regex ($platform) { '^gba-' { @('.gba') } '^gb-' { @('.gb') } '^gbc-' { @('.gbc', '.gb') } '^ds-' { @('.nds') } default { @() } }
    if (-not $exts.Count -or -not (Test-Path -LiteralPath $dir)) { return @() }
    $sub = switch -Regex ($platform) { '^gba-' { 'GBA' } '^gb-' { 'GB' } '^gbc-' { 'GBC' } '^ds-' { 'NDS' } }
    $romDirs = @()
    if ($script:RomsRoot) { $romDirs += (Join-Path $script:RomsRoot $sub) }
    $romDirs += @(Dirs-Of $(if ($platform -like 'ds-*') { 'melonDS' } else { 'VBA-M' }))
    $roms = @(foreach ($d in $romDirs) { if (Test-Path -LiteralPath $d) { Get-ChildItem -LiteralPath $d -Recurse -Depth 3 -File -ErrorAction SilentlyContinue | Where-Object { $exts -contains $_.Extension.ToLowerInvariant() } } })
    $bases = @($roms | ForEach-Object { $_.BaseName })
    $done = @()
    foreach ($sv in @(Get-ChildItem -LiteralPath $dir -File -Filter '*.sav' -ErrorAction SilentlyContinue)) {
        if ($bases -contains $sv.BaseName) { continue }
        $k = Name-Key $sv.BaseName
        if (-not $k) { continue }
        $m = @($roms | Where-Object { (Name-Key $_.BaseName) -eq $k } | Select-Object -ExpandProperty BaseName -Unique)
        if ($m.Count -ne 1) { continue }
        $new = Join-Path $dir ($m[0] + '.sav')
        if (Test-Path -LiteralPath $new) { continue }
        Rename-Item -LiteralPath $sv.FullName -NewName ($m[0] + '.sav')
        $twin = Join-Path $dir ($sv.BaseName + '.srm')
        if (Test-Path -LiteralPath $twin) { Remove-Item -LiteralPath $twin -Force }
        $done += "$($sv.Name) -> $($m[0]).sav"
    }
    return $done
}

# Every file of a folder copied into another (Syncthing's own files left out; nothing there already is replaced).
function Copy-Saves($from, $to) {
    $n = 0
    if (-not $from -or -not (Test-Path -LiteralPath $from)) { return 0 }
    New-Item -ItemType Directory -Force -Path $to | Out-Null
    foreach ($f in @(Get-ChildItem -LiteralPath $from -Recurse -File -Force -ErrorAction SilentlyContinue)) {
        $rel = $f.FullName.Substring($from.TrimEnd('\').Length).TrimStart('\')
        if ($rel -match '(^|\\)\.st(folder|versions)(\\|$)' -or $f.Name -like '.st*' -or $f.Name -like '~syncthing~*' -or $f.Name -like '.syncthing.*') { continue }
        $dest = Join-Path $to $rel
        if (Test-Path -LiteralPath $dest) { continue }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $f.FullName -Destination $dest
        $n++
    }
    return $n
}

# ---------------------------------------------------------------- an emulator's save-folder setting

function Read-Ini($path) {
    $text = [IO.File]::ReadAllText($path)
    if ($text.Length -and [int]$text[0] -eq 0xFEFF) { $text = $text.Substring(1) }
    $nl = if ($text -match "`r`n") { "`r`n" } else { "`n" }
    $list = New-Object 'System.Collections.Generic.List[string]'
    foreach ($line in ($text -split "`r?`n")) { $list.Add($line) }
    return [pscustomobject]@{ Path = $path; Lines = $list; Nl = $nl; Original = $text }
}
function Save-Ini($ini) {
    $text = ($ini.Lines -join $ini.Nl)
    if ($text -eq $ini.Original) { return $false }
    Copy-Item -LiteralPath $ini.Path -Destination "$($ini.Path).before-folder-check-$(Get-Date -Format 'yyyyMMdd-HHmmss')" -Force
    [IO.File]::WriteAllText($ini.Path, $text, (New-Object Text.UTF8Encoding($false)))
    return $true
}
function Set-IniKey($ini, $section, $key, $value, $sep) {
    $L = $ini.Lines
    $rx = '^\s*' + [regex]::Escape($key) + '\s*='
    $start = -1; $end = $L.Count
    if ($section) {
        for ($i = 0; $i -lt $L.Count; $i++) { if ($L[$i].Trim() -eq "[$section]") { $start = $i; break } }
        if ($start -lt 0) {
            while ($L.Count -and $L[$L.Count - 1].Trim() -eq '') { $L.RemoveAt($L.Count - 1) }
            if ($L.Count) { $L.Add('') }
            $L.Add("[$section]"); $L.Add("$key$sep$value"); return
        }
        for ($j = $start + 1; $j -lt $L.Count; $j++) { if ($L[$j].TrimStart().StartsWith('[')) { $end = $j; break } }
    }
    for ($i = $start + 1; $i -lt $end; $i++) { if ($L[$i] -match $rx) { $L[$i] = "$key$sep$value"; return } }
    $at = $end
    while ($at - 1 -gt $start -and $L[$at - 1].Trim() -eq '') { $at-- }
    $L.Insert($at, "$key$sep$value")
}
function Get-IniKey($ini, $section, $key) {
    $rx = '^\s*' + [regex]::Escape($key) + '\s*=\s*(.*)$'
    $in = -not $section
    foreach ($l in $ini.Lines) {
        $t = $l.Trim()
        if ($t.StartsWith('[')) { $in = $section -and ($t -eq "[$section]"); continue }
        if ($in -and $l -match $rx) { return $Matches[1].Trim().Trim('"') }
    }
    return $null
}

# VBA-M's or mGBA's settings file ($null: it hasn't made one yet). mGBA keeps it beside itself when portable.ini is there.
function Emu-Config($emu, $dir) {
    $c = switch ($emu) {
        'VBA-M' { @((Join-Path $dir 'vbam.ini'), (Join-Path $env:APPDATA 'visualboyadvance-m\vbam.ini'), (Join-Path $env:LOCALAPPDATA 'visualboyadvance-m\vbam.ini')) }
        'mGBA' { if (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) { @((Join-Path $dir 'config.ini')) } else { @((Join-Path $env:APPDATA 'mGBA\config.ini')) } }
        default { @() }
    }
    return @($c | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1)[0]
}
# The save folder VBA-M or mGBA is set to ($null: none, so each game's save goes beside it).
function Emu-SaveDir($emu, $dir) {
    $cfg = Emu-Config $emu $dir
    if (-not $cfg) { return $null }
    $v = if ($emu -eq 'VBA-M') { Get-IniKey (Read-Ini $cfg) 'General' 'BatteryDir' } else { Get-IniKey (Read-Ini $cfg) 'ports.qt' 'savegamePath' }
    if (-not $v) { return $null }
    if (-not [IO.Path]::IsPathRooted($v)) { $v = Join-Path $dir $v }
    return $v.TrimEnd('\', '/')
}

# Tells VBA-M, mGBA or melonDS to keep (and look for) its saves in $path: its own settings file, backed up first. Returns
# @{ Warn = why it couldn't, or $null; Changed = whether the setting was different }.
function Point-Emulator($set, $dir, $path) {
    $exe = @(Exes $set | Where-Object { (Split-Path -Parent $_) -eq $dir })[0]
    if ($exe -and -not $Test -and @(Get-Process -ErrorAction SilentlyContinue | Where-Object { try { $_.Path -ieq $exe } catch { $false } }).Count) {
        return @{ Warn = "$set is open, so it can't be told where its saves are: close $set and run this again."; Changed = $false }
    }
    if ($set -eq 'VBA-M') {
        $ini = Emu-Config 'VBA-M' $dir
        if (-not $ini) { return @{ Warn = 'Open VBA-M once and close it, then run this again (it hasn''t made its settings yet).'; Changed = $false } }
        $i = Read-Ini $ini
        Set-IniKey $i 'General' 'BatteryDir' $path '='
        return @{ Warn = $null; Changed = (Save-Ini $i) }
    }
    if ($set -eq 'mGBA') {
        $ini = Emu-Config 'mGBA' $dir
        if (-not $ini) { return @{ Warn = 'Open mGBA once and close it, then run this again (it hasn''t made its settings yet).'; Changed = $false } }
        $i = Read-Ini $ini
        Set-IniKey $i 'ports.qt' 'savegamePath' $path '='
        return @{ Warn = $null; Changed = (Save-Ini $i) }
    }
    if ($set -eq 'melonDS') {
        $cfg = @((Join-Path $dir 'portable\melonDS.toml'), (Join-Path $dir 'melonDS.toml'), (Join-Path $env:LOCALAPPDATA 'melonDS\melonDS.toml'),
                 (Join-Path $env:APPDATA 'melonDS\melonDS.toml'), (Join-Path $dir 'melonDS.ini')) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (-not $cfg) { return @{ Warn = 'Open melonDS once and close it, then run this again (it hasn''t made its settings yet).'; Changed = $false } }
        $i = Read-Ini $cfg
        if ($cfg -like '*.toml') { Set-IniKey $i 'Instance0' 'SaveFilePath' ('"' + ($path -replace '\\', '/') + '"') ' = ' }
        else { Set-IniKey $i $null 'SaveFilePath' $path '=' }
        return @{ Warn = $null; Changed = (Save-Ini $i) }
    }
    return @{ Warn = $null; Changed = $false }
}

# What each console's folder shares: its save files only (the same list the hub keeps). Set on this PC too, so
# Syncthing here never offers the rest (an emulator's own files beside the saves): the hub would never take them,
# and Syncthing would show it as waiting at 99% for ever.
$KeepLines = '{"gb-vbam":["!(?i)/*.sav","!(?i)/*.srm","!(?i)/*.rtc","*"],"gbc-vbam":["!(?i)/*.sav","!(?i)/*.srm","!(?i)/*.rtc","*"],"gba-mgba":["!(?i)/*.sav","!(?i)/*.srm","!(?i)/*.rtc","*"],"ds-melonds":["!(?i)/*.sav","!(?i)/*.dsv","!(?i)/*.rtc","!(?i)/advanced_drastic/saves/*.dsv","(?i)/advanced_drastic/saves/**","!(?i)/advanced_drastic/saves","(?i)/advanced_drastic/**","!(?i)/advanced_drastic","*"],"3ds-citra":["(?i)/Nintendo 3DS/*/*/title/0004000e","(?i)/Nintendo 3DS/*/*/title/0004008c","!(?i)/Nintendo 3DS","*"],"n64-project64":["!(?i)/*.srm","!(?i)/*.eep","!(?i)/*.sra","!(?i)/*.fla","!(?i)/*.mpk","!/*-????????????????????????????????","*"],"gc-dolphin":["!(?i)/USA","!(?i)/EUR","!(?i)/JAP","!(?i)/*.raw","*"],"wii-dolphin":["!(?i)/title","*"],"switch-ryujinx":["!(?i)/save","*"],"ps1-duckstation":["!(?i)/*.mcd","!(?i)/*.mcr","!(?i)/*.mc","!(?i)/*.srm","*"],"ps2-pcsx2":["!(?i)/*.ps2","*"],"x360-xenia":["!/????????????????","*"],"wiiu-cemu":["!/00050000","*"],"nes-retroarch":["!(?i)/*.srm","!(?i)/*.sav","!(?i)/*.rtc","*"],"snes-retroarch":["!(?i)/*.srm","!(?i)/*.sav","!(?i)/*.rtc","*"],"sms-retroarch":["!(?i)/*.srm","!(?i)/*.sav","!(?i)/*.rtc","*"],"gg-retroarch":["!(?i)/*.srm","!(?i)/*.sav","!(?i)/*.rtc","*"],"md-retroarch":["!(?i)/*.srm","!(?i)/*.sav","!(?i)/*.rtc","*"],"psp-ppsspp":["!/[A-Z][A-Z][A-Z][A-Z][0-9][0-9][0-9][0-9][0-9]*","*"]}' | ConvertFrom-Json

function Suggest($id, $label) {
    $platform = ($id -split '@')[0]
    if ($platform -like 'roms-*') { return @{ Path = (Join-Path $env:USERPROFILE 'Retro Cloud ROMs'); Found = $true; Wait = $null } }
    if ($platform -match '^(gb|gbc|gba|ds)-') {
        $h = Home-For $platform $label $id
        if ($h.Why) { return @{ Path = $h.Path; Found = $false; Wait = $null; Shared = $h.Why } }
        if ($h.Set) { return @{ Path = $h.Path; Found = $true; Wait = $null; Set = $h.Set; Dir = $h.Dir } }
    }
    $places = @(Save-Places $platform)
    $have = @($places | Where-Object { Test-Path -LiteralPath $_ })
    if ($have.Count) { return @{ Path = $have[0]; Found = $true; Wait = $null } }
    # No save folder of the emulator's yet. Its emulator is here (it makes the folder the first time a game saves):
    # wait for that, as a folder anywhere else would stay empty. No emulator: a new folder to point the emulator at.
    $safe = ($label -replace '[\\/:*?"<>|]', '-').Trim()
    if (-not $safe) { $safe = $platform }
    $emus = @(Emus-Here $platform)
    return @{ Path = (Join-Path $env:USERPROFILE "Retro Cloud\$safe"); Found = $false; Wait = $(if ($emus.Count) { $emus[0] } else { $null }) }
}

# ---------------------------------------------------------------- the questions (a window; none when checking)

function Ask-Places($offers) {
    if ($Test -or -not $offers.Count) { return @($offers | Where-Object { -not $_.Wait -and -not $_.Shared }) }
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    $form = New-Object Windows.Forms.Form
    $form.Text = 'Retro Cloud folder check'
    $form.Size = New-Object Drawing.Size(900, [Math]::Min(820, 210 + 110 * $offers.Count))
    $form.StartPosition = 'CenterScreen'; $form.Font = New-Object Drawing.Font('Segoe UI', 9.5); $form.AutoScroll = $true
    $y = 12
    $intro = New-Object Windows.Forms.Label
    $intro.Text = "Retro Cloud shares these folders with this PC, but they aren't set up here yet. Check where each one goes (an emulator's own save folder where one was found), then press Set up. Untick one to leave it for now."
    $intro.Location = New-Object Drawing.Point(12, $y); $intro.Size = New-Object Drawing.Size(850, 40); $form.Controls.Add($intro)
    $y += 48
    if ($script:Known -and ($offers | Where-Object { $_.Id -eq $script:Known.Folder })) {
        $k = New-Object Windows.Forms.Label
        $k.Text = $script:Known.Note; $k.ForeColor = [Drawing.Color]::DarkBlue
        $k.Location = New-Object Drawing.Point(12, $y); $k.Size = New-Object Drawing.Size(850, 40); $form.Controls.Add($k)
        $y += 44
    }
    $rows = @()
    foreach ($o in $offers) {
        $cb = New-Object Windows.Forms.CheckBox
        $cb.Text = "$($o.Label)   ($($o.Id))"; $cb.Checked = -not $o.Wait -and -not $o.Shared; $cb.Font = New-Object Drawing.Font('Segoe UI', 9.5, [Drawing.FontStyle]::Bold)
        $cb.Location = New-Object Drawing.Point(12, $y); $cb.Size = New-Object Drawing.Size(850, 24); $form.Controls.Add($cb)
        $y += 26
        $box = New-Object Windows.Forms.TextBox
        $box.Text = $o.Path; $box.Location = New-Object Drawing.Point(30, $y); $box.Size = New-Object Drawing.Size(720, 24); $form.Controls.Add($box)
        $br = New-Object Windows.Forms.Button
        $br.Text = 'Browse...'; $br.Location = New-Object Drawing.Point(758, ($y - 1)); $br.Size = New-Object Drawing.Size(100, 27); $form.Controls.Add($br)
        $br.Tag = $box
        $br.Add_Click({ param($s, $e) $d = New-Object Windows.Forms.FolderBrowserDialog; $d.SelectedPath = $s.Tag.Text; if ($d.ShowDialog() -eq 'OK') { $s.Tag.Text = $d.SelectedPath } })
        $y += 28
        $h = New-Object Windows.Forms.Label
        $h.Text = $(if ($o.Shared) { "$($o.Shared) " } elseif ($o.Found) { 'Found on this PC. ' } elseif ($o.Wait) { "$($o.Wait) hasn't made its save folder yet: play a game, save once, then run this again (or Browse to where it saves). " } else { 'No save folder found for it here: a new folder. ' }) + (Hint $o.Platform)
        $h.ForeColor = [Drawing.Color]::DimGray; $h.Location = New-Object Drawing.Point(30, $y); $h.Size = New-Object Drawing.Size(830, 36); $form.Controls.Add($h)
        $y += 46
        $rows += @{ Offer = $o; Check = $cb; Box = $box }
    }
    $ok = New-Object Windows.Forms.Button
    $ok.Text = 'Set up'; $ok.Location = New-Object Drawing.Point(640, $y); $ok.Size = New-Object Drawing.Size(110, 30); $ok.DialogResult = 'OK'; $form.Controls.Add($ok)
    $no = New-Object Windows.Forms.Button
    $no.Text = 'Cancel'; $no.Location = New-Object Drawing.Point(758, $y); $no.Size = New-Object Drawing.Size(100, 30); $no.DialogResult = 'Cancel'; $form.Controls.Add($no)
    $form.AcceptButton = $ok; $form.CancelButton = $no
    if ($form.ShowDialog() -ne 'OK') { return @() }
    return @($rows | Where-Object { $_.Check.Checked -and $_.Box.Text.Trim() } | ForEach-Object { $_.Offer.Path = $_.Box.Text.Trim().TrimEnd('\'); $_.Offer })
}

# ---------------------------------------------------------------- run

try {
    Write-Host ''
    Write-Host '  Retro Cloud folder check' -ForegroundColor Cyan
    Write-Host '  Makes this PC''s Syncthing match what Retro Cloud shares with it. Only Syncthing''s settings change.'
    Write-Host ''
    $home_ = Find-StHome
    $script:StHome = $home_
    if (-not $home_) { throw "Syncthing isn't set up on this PC (no settings found). Install and start Syncthing, add Retro Cloud from the dashboard (Add a device), then run this again." }
    Connect-St $home_
    try { [void](St GET '/rest/system/ping') } catch { throw "Syncthing isn't running. Start it (from the Start menu or its tray icon), then run this again." }
    $me = (St GET '/rest/system/status').myID
    $script:Known = $KnownPcs[$me]
    if ($script:Known) { Write-Host "  This is $($script:Known.Name)." -ForegroundColor Cyan }

    # Retro Cloud itself, as a device
    $devices = @(St GET '/rest/config/devices')
    if (-not ($devices | Where-Object { $_.deviceID -eq $Hub })) {
        $pendDev = St GET '/rest/cluster/pending/devices'
        if ($pendDev.PSObject.Properties.Name -contains $Hub) {
            $d = St GET '/rest/config/defaults/device'
            $d.deviceID = $Hub; $d.name = 'Retro Cloud'
            [void](St PUT "/rest/config/devices/$Hub" $d)
            Note 'Retro Cloud' 'Fixed' 'It was asking to connect: accepted.'
        } else {
            Note 'Retro Cloud' 'Needs you' "This PC isn't connected to Retro Cloud. On the dashboard: Saves > Add a device, add this PC (its id is $me), then run this again."
        }
    } else {
        $conn = (St GET '/rest/system/connections').connections.$Hub
        if (-not ($conn -and $conn.connected)) { Note 'Retro Cloud' 'Not reachable now' 'Syncthing can''t reach the hub right now (internet off, or the hub restarting). The settings are checked anyway.' }
        else { Note 'Retro Cloud' 'OK' 'Connected.' }
    }

    # Folders Retro Cloud offers that aren't here: waiting to be added, or once ignored
    $folders = @(St GET '/rest/config/folders')
    $haveIds = @($folders | ForEach-Object { $_.id })
    $offers = @()
    $pending = if ($Test -and $env:RC_FIX_TEST_PENDING) { $env:RC_FIX_TEST_PENDING | ConvertFrom-Json } else { St GET '/rest/cluster/pending/folders' }
    foreach ($prop in $pending.PSObject.Properties) {
        $by = $prop.Value.offeredBy.PSObject.Properties | Where-Object { $_.Name -eq $Hub } | Select-Object -First 1
        if ($by -and $haveIds -notcontains $prop.Name) { $offers += @{ Id = $prop.Name; Label = [string]$by.Value.label; Ignored = $false } }
    }
    $hubDev = $devices | Where-Object { $_.deviceID -eq $Hub } | Select-Object -First 1
    if ($hubDev -and $hubDev.ignoredFolders) {
        foreach ($ig in @($hubDev.ignoredFolders)) {
            if ($haveIds -notcontains $ig.id -and -not ($offers | Where-Object { $_.Id -eq $ig.id })) { $offers += @{ Id = [string]$ig.id; Label = [string]$ig.label; Ignored = $true } }
        }
    }
    Write-Host '  Looking for your emulators'' save folders (this takes a moment)...'
    $script:Found = Find-Emulators
    # Each suggested place is promised to its folder as it's made, so two offers never get the same one (GBA first).
    Set-Places $folders
    foreach ($o in (GameBoy-First $offers)) {
        if (-not $o.Label) { $o.Label = $o.Id }
        $o.Platform = ($o.Id -split '@')[0]
        $s = Suggest $o.Id $o.Label
        $o.Path = $s.Path; $o.Found = $s.Found; $o.Wait = $s.Wait; $o.Set = $s.Set; $o.Dir = $s.Dir; $o.Shared = $s.Shared
        if (-not $o.Wait -and -not $o.Shared) { Promise $o.Path $o.Id $o.Label }
    }
    $chosen = @(Ask-Places $offers)
    Set-Places $folders
    foreach ($o in $offers) {
        if (-not ($chosen | Where-Object { $_.Id -eq $o.Id })) {
            if ($o.Shared) { Note $o.Label 'Needs you' $o.Shared; continue }
            $why = if ($o.Wait) { "$($o.Wait) is on this PC but hasn't made its save folder yet: play a game, save once, then run this again." } else { 'Not set up (unticked). Run this again any time.' }
            Note $o.Label 'Left for now' $why; continue
        }
        $clash = Clash-With $o.Path $o.Id
        if ($clash) { Note $o.Label 'Needs you' $clash; continue }
        Promise $o.Path $o.Id $o.Label
        New-Item -ItemType Directory -Force -Path $o.Path | Out-Null
        $f = St GET '/rest/config/defaults/folder'
        $f.id = $o.Id; $f.label = $o.Label; $f.path = $o.Path; $f.type = 'sendreceive'; $f.paused = $false
        $f.devices = @(@{ deviceID = $me }, @{ deviceID = $Hub })
        [void](St PUT "/rest/config/folders/$([uri]::EscapeDataString($o.Id))" $f)
        if ($o.Set) { $pe = Point-Emulator $o.Set $o.Dir $o.Path; if ($pe.Warn) { Note "$($o.Set)" 'Needs you' $pe.Warn } }
        $how = if ($o.Set) { "on a Saves folder beside $($o.Set), which now saves there" } elseif ($o.Found) { 'on the emulator''s own save folder' } else { 'on a new folder: point the emulator''s save folder at it' }
        $extra = if ($script:Known -and $o.Id -eq $script:Known.Folder) { ' ' + $script:Known.Note } else { '' }
        Note $o.Label 'Fixed' "Added $how ($($o.Path)).$(if ($o.Ignored) { ' It had been ignored before.' })$extra"
    }
    if ($hubDev -and @($hubDev.ignoredFolders | Where-Object { $chosen.Id -contains $_.id }).Count) {
        $d = St GET "/rest/config/devices/$Hub"
        $d.ignoredFolders = @($d.ignoredFolders | Where-Object { $chosen.Id -notcontains $_.id })
        [void](St PUT "/rest/config/devices/$Hub" $d)
    }

    # Auto Accept: Syncthing adds each folder Retro Cloud offers by itself, with no proper place (how they end up as
    # "gba-mgba sam"). Off: each one is set up here, where its emulator saves.
    if ($hubDev -and $hubDev.autoAcceptFolders) {
        [void](St PATCH "/rest/config/devices/$Hub" @{ autoAcceptFolders = $false })
        Note 'Retro Cloud' 'Fixed' 'Auto Accept switched off (it was adding Retro Cloud''s folders with no proper place).'
    }
    $romsF = @($folders | Where-Object { $_.id -like 'roms-*' })[0]
    if ($romsF) { $script:RomsRoot = Abs-Path $romsF.path }

    # Folders Syncthing made by itself (no full path): each moved to where its emulator saves, after showing the plan.
    $autoMade = @($folders | Where-Object { -not [IO.Path]::IsPathRooted($_.path) -and ($_.devices | Where-Object { $_.deviceID -eq $Hub }) })
    # Two Retro Cloud folders on one place (each console needs its own): the one that isn't where its console saves moves.
    $byPlace = @{}
    foreach ($f in $folders) {
        if (-not ($f.devices | Where-Object { $_.deviceID -eq $Hub }) -or -not [IO.Path]::IsPathRooted($f.path)) { continue }
        $k = [IO.Path]::GetFullPath($f.path).TrimEnd('\').ToLowerInvariant()
        if (-not $byPlace.ContainsKey($k)) { $byPlace[$k] = @() }
        $byPlace[$k] += $f
    }
    $shared = @(foreach ($k in @($byPlace.Keys)) {
        if ($byPlace[$k].Count -lt 2) { continue }
        # The ROMs folder sharing a place with a save folder isn't moved here (it holds the games, and moving it would
        # leave them behind): it's explained further down, for the person to sort out with your Retro Cloud admin.
        if (@($byPlace[$k] | Where-Object { $_.id -like 'roms-*' }).Count) { continue }
        # Who stays is decided in turn, GBA first: VBA-M and mGBA keep GB, GBC and GBA saves in one folder.
        $script:Places.Remove($k)
        foreach ($f in (GameBoy-First $byPlace[$k])) {
            $label = if ($f.label) { $f.label } else { $f.id }
            $h = Home-For (($f.id -split '@')[0]) $label $f.id
            if ([IO.Path]::GetFullPath($h.Path).TrimEnd('\').ToLowerInvariant() -ne $k) { $f } else { Promise $h.Path $f.id $label }
        }
    })
    $moved = @()
    if ($autoMade.Count -or $shared.Count) {
        $plans = @(foreach ($f in (GameBoy-First (@($autoMade) + @($shared)))) {
            $label = if ($f.label) { $f.label } else { $f.id }
            $h = Home-For (($f.id -split '@')[0]) $label $f.id
            $clash = Clash-With $h.Path $f.id
            if ($clash) { Note $label 'Needs you' "It has no proper place ($($f.path)), and it can't go to $($h.Path): $clash"; continue }
            Promise $h.Path $f.id $label
            $own = $autoMade -contains $f
            [pscustomobject]@{ F = $f; Label = $label; Old = $(if ($own) { Abs-Path $f.path } else { $null }); New = $h.Path; Set = $h.Set; Dir = $h.Dir; Why = $h.Why }
        })
        $ok = $Test -or -not $plans.Count
        if (-not $ok) {
            Add-Type -AssemblyName System.Windows.Forms
            $lines = ($plans | ForEach-Object { "  $($_.Label)  ->  $($_.New)" + $(if ($_.Set) { "   ($($_.Set) is set to save there)" } else { '' }) }) -join "`n"
            $ok = [Windows.Forms.MessageBox]::Show("These Retro Cloud folders aren't where their emulator saves (made by Syncthing on its own, or sharing another console's folder):`n`n$lines`n`nMove each one there? Every save in them is copied across first, and Game Boy/DS saves are renamed to match their games. Nothing is deleted.", 'Retro Cloud folder check', 'YesNo', 'Question') -eq 'Yes'
        }
        if (-not $ok) { foreach ($p in $plans) { Note $p.Label 'Needs you' "It has no proper place ($($p.F.path)). Run this again and choose Yes to move it to $($p.New)." } }
        else {
            foreach ($p in $plans) {
                $fid = [uri]::EscapeDataString($p.F.id)
                $platform = ($p.F.id -split '@')[0]
                try {
                    # Renamed where they are first, and the hub told, so the old names don't come back to the new place.
                    $ren = @(Rename-To-Roms $p.Old $platform)
                    if ($ren.Count) {
                        [void](St POST "/rest/db/scan?folder=$fid")
                        $caught = $env:RC_FIX_TEST_NOWAIT -eq '1'
                        for ($i = 0; -not $caught -and $i -lt 24; $i++) {
                            Start-Sleep -Seconds 5
                            $c = St GET "/rest/db/completion?folder=$fid&device=$Hub"
                            $caught = $c.completion -ge 100 -and $c.needItems -eq 0
                        }
                        if (-not $caught) { Note $p.Label 'Left for now' "Renamed to match their games ($($ren -join '; ')), but Retro Cloud hasn't caught up yet: run this again in a minute to finish moving it."; continue }
                    }
                    $n = Copy-Saves $p.Old $p.New
                    New-Item -ItemType Directory -Force -Path $p.New | Out-Null
                    $cfgF = St GET "/rest/config/folders/$fid"
                    [void](St DELETE "/rest/config/folders/$fid")
                    $cfgF.path = $p.New; $cfgF.paused = $false; $cfgF.type = 'sendreceive'
                    [void](St PUT "/rest/config/folders/$fid" $cfgF)
                    $moved += $p.F.id
                    $msg = "Moved to $($p.New)" + $(if ($n) { " ($n save file(s) copied across)" } else { '' }) + '.'
                    if ($ren.Count) { $msg += ' Renamed to match their games: ' + ($ren -join '; ') + '.' }
                    if ($p.Set) {
                        $pe = Point-Emulator $p.Set $p.Dir $p.New
                        $msg += $(if ($pe.Warn) { " $($pe.Warn)" } else { " $($p.Set) now saves there." })
                    }
                    if ($p.Why) { $msg += " $($p.Why)" }
                    Note $p.Label 'Fixed' $msg
                } catch { Note $p.Label 'Needs you' "Couldn't move it: $($_.Exception.Message)" }
            }
            $folders = @(St GET '/rest/config/folders')
        }
    }
    Set-Places @(St GET '/rest/config/folders')   # what's really there now (a place promised to a move that wasn't made is free again)

    # Every Retro Cloud folder already here: shared with Retro Cloud, running, synced both ways, healthy
    foreach ($f in $folders) {
        if ($moved -contains $f.id) { continue }
        $isRc = ($f.devices | Where-Object { $_.deviceID -eq $Hub }) -or ($f.id -match '@[a-z0-9]+$' -and $f.id -match '^[a-z0-9]+-[a-z0-9]+@')
        if (-not $isRc) { continue }
        $name = if ($f.label) { $f.label } else { $f.id }
        # A save folder that is the Retro Cloud ROMs folder, or inside it, or holding it: Syncthing would send the games
        # into the saves (and the saves into the games). Explained and left exactly as it is, as either could be the one to move.
        if ($f.id -notlike 'roms-*') {
            $at = At $f
            $over = @($folders | Where-Object { $_.id -like 'roms-*' } | ForEach-Object { At $_ } | Where-Object { $_ -and $at -and ((Inside $at $_) -or (Inside $_ $at)) })[0]
            if ($over) {
                Note $name 'Needs you' "It and your Retro Cloud ROMs folder ($over) are on the same place, or one is inside the other, so Syncthing would send games into the saves and saves into the games. Nothing was changed: ask your Retro Cloud admin to move one of them."
                continue
            }
        }
        $fixes = @()
        $patch = @{}
        if (-not ($f.devices | Where-Object { $_.deviceID -eq $Hub })) {
            $patch.devices = @($f.devices) + @(@{ deviceID = $Hub; introducedBy = ''; encryptionPassword = '' }); $fixes += 'shared with Retro Cloud again'
        }
        if ($f.paused) { $patch.paused = $false; $fixes += 'unpaused' }
        if ($f.type -ne 'sendreceive') { $patch.type = 'sendreceive'; $fixes += "set to send and receive (it was $($f.type))" }
        if (-not (Test-Path -LiteralPath $f.path)) {
            Note $name 'Needs you' "Its folder isn't there any more ($($f.path)). If it moved: in Syncthing remove this folder (the files stay), then run this again to add it in the right place."
            continue
        }
        # Not where its emulator keeps the saves (made before the emulator had saved, say): an empty one is moved there.
        $platform = ($f.id -split '@')[0]
        $here = [IO.Path]::GetFullPath($f.path).TrimEnd('\')
        # GB, GBC and GBA aren't moved this way: their emulators keep all three consoles' saves in one folder, so another
        # place holding saves doesn't mean this folder is in the wrong one.
        $saves = @(if ($platform -notmatch '^(gb|gbc|gba)-') { Save-Places $platform | Where-Object { Has-Saves $_ $platform } })
        if ($saves.Count -and -not ($saves | Where-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') -ieq $here })) {
            $emu = @(Emus-For $platform)[0]
            if (Has-Files $f.path) {
                Note $name 'Needs you' "It's at $($f.path), but $emu keeps its saves in $($saves[0]). Ask your Retro Cloud admin before moving it (both places hold files)."
                continue
            }
            $clash = Clash-With $saves[0] $f.id
            if ($clash) { Note $name 'Needs you' "It's at $($f.path) (empty), but $emu keeps its saves in $($saves[0]). $clash"; continue }
            $ok = $Test
            if (-not $Test) {
                Add-Type -AssemblyName System.Windows.Forms
                $ok = [Windows.Forms.MessageBox]::Show("Your $name folder is at`n$($f.path)`nand it's empty, but $emu keeps its saves in`n$($saves[0])`n`nMove the Retro Cloud folder there? Nothing is lost: the old one is empty.", 'Retro Cloud folder check', 'YesNo', 'Question') -eq 'Yes'
            }
            if (-not $ok) { Note $name 'Needs you' "It's at $($f.path) (empty), but $emu keeps its saves in $($saves[0]). Run this again to move it."; continue }
            $cfgF = St GET "/rest/config/folders/$([uri]::EscapeDataString($f.id))"
            [void](St DELETE "/rest/config/folders/$([uri]::EscapeDataString($f.id))")
            $cfgF.path = $saves[0]; $cfgF.paused = $false; $cfgF.type = 'sendreceive'
            if (-not ($cfgF.devices | Where-Object { $_.deviceID -eq $Hub })) { $cfgF.devices = @($cfgF.devices) + @(@{ deviceID = $Hub }) }
            [void](St PUT "/rest/config/folders/$([uri]::EscapeDataString($f.id))" $cfgF)
            Note $name 'Fixed' "Moved to where $emu keeps its saves ($($saves[0])); it was on an empty folder ($($f.path))."
            continue
        }
        if ($platform -match '^(gb|gbc|gba|ds)-') {
            $h = Home-For $platform $name $f.id
            if ($h.Set -and ([IO.Path]::GetFullPath($h.Path).TrimEnd('\') -ieq $here)) {
                $pe = Point-Emulator $h.Set $h.Dir $h.Path
                if ($pe.Warn) { Note $name 'Needs you' $pe.Warn; continue }
                if ($pe.Changed) { $fixes += "$($h.Set) told to keep and look for its saves here (it was still using the folder beside the games)" }
            }
        }
        if (-not (Test-Path -LiteralPath (Join-Path $f.path $f.markerName))) {
            New-Item -ItemType Directory -Force -Path (Join-Path $f.path $f.markerName) | Out-Null
            $fixes += "its Syncthing marker ($($f.markerName)) put back"
        }
        if ($patch.Count) { [void](St PATCH "/rest/config/folders/$([uri]::EscapeDataString($f.id))" $patch) }
        if ($fixes.Count) { try { [void](St POST "/rest/db/scan?folder=$([uri]::EscapeDataString($f.id))") } catch { } }
        $problem = $null
        try {
            $errs = St GET "/rest/folder/errors?folder=$([uri]::EscapeDataString($f.id))"
            $list = @($errs.errors | Where-Object { $_ })
            if ($list.Count) { $problem = "$($list.Count) file(s) won't sync, e.g. $($list[0].path): $($list[0].error)" }
            $st = St GET "/rest/db/status?folder=$([uri]::EscapeDataString($f.id))"
            if (-not $problem -and $st.state -eq 'error' -and -not $fixes.Count) { $problem = "Syncthing reports an error on it: $($st.error)" }
        } catch { }
        if ($fixes.Count) { Note $name 'Fixed' (($fixes -join '; ') + '.') }
        if ($problem) { Note $name 'Needs you' $problem }
        if (-not $fixes.Count -and -not $problem) { Note $name 'OK' $f.path }
    }

    # Each folder of this person's offers only its save files (where it has no filter of its own yet).
    $filtered = @()
    foreach ($f in @(St GET '/rest/config/folders')) {
        if ($f.id -notmatch '@' -or $f.id -like 'roms-*' -or -not ($f.devices | Where-Object { $_.deviceID -eq $Hub })) { continue }
        $at = Abs-Path $f.path
        if (-not $at -or -not (Test-Path -LiteralPath $at)) { continue }   # setting it would make the missing folder again
        $want = $KeepLines.(($f.id -split '@')[0])
        if (-not $want) { continue }
        $fid = [uri]::EscapeDataString($f.id)
        $cur = @((St GET "/rest/db/ignores?folder=$fid").ignore | Where-Object { $_ })
        if ($cur.Count) { continue }
        [void](St POST "/rest/db/ignores?folder=$fid" @{ ignore = @('// Retro Cloud: only this console''s save files sync from here (as on the hub)') + @($want) })
        $filtered += $(if ($f.label) { $f.label } else { $f.id })
    }
    if ($filtered.Count) { Note 'Saves only' 'Fixed' ('Only save files are offered from: ' + ($filtered -join ', ') + ' (anything else in those folders stays on this PC).') }

    Write-Host ''
    foreach ($r in $Results) {
        $colour = switch ($r.Result) { 'OK' { 'Green' } 'Fixed' { 'Cyan' } 'Needs you' { 'Yellow' } default { 'Gray' } }
        Write-Host ('  {0,-34} {1,-18} {2}' -f $r.What, $r.Result, $r.Detail) -ForegroundColor $colour
    }
    $fixed = @($Results | Where-Object { $_.Result -eq 'Fixed' }).Count
    $needs = @($Results | Where-Object { $_.Result -eq 'Needs you' }).Count
    Write-Host ''
    Write-Host ("  Done. {0} fixed, {1} for you to look at. The dashboard's Problems list catches up within a few minutes." -f $fixed, $needs) -ForegroundColor Cyan
    Write-Host ''
    if ($Test) { $Results | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath $env:RC_FIX_REPORT -Encoding utf8 }
} catch {
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Yellow
    if ($Test) { @([pscustomobject]@{ What = 'run'; Result = 'Stopped'; Detail = $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage }) | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_FIX_REPORT -Encoding utf8 }
    exit 1
}
