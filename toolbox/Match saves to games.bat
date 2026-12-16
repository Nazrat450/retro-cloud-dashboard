@echo off
:: Checks every console's saves match this PC's games (names, dumps, memory card settings) and each emulator looks in its Retro Cloud folder
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_MSG_TEST pause
exit /b
##PS##
# Retro Cloud: match saves to games. The "it says New Game but my save is there" fixer. For each console's Retro Cloud
# folder on this PC (from Syncthing's settings) it checks what makes an emulator miss a save that's there:
#   GB, GBC, GBA, DS, NES, SNES, Master System, Game Gear, Mega Drive - the save must be named exactly as the game
#     file, in the folder the emulator saves to. Each emulator's save folder (VBA-M, mGBA, melonDS, RetroArch) is set to
#     the one that puts the most of this PC's games' saves in their Retro Cloud folders, and a save named a little
#     differently from its game ("Pokemon Fire Red.sav") is renamed to the game's name (with its twins: .srm .rtc...).
#   N64 - Project64 keeps a game's saves in a folder named after the game and its exact copy (dump). A save made with
#     another copy of the game is renamed to this copy's folder. Its save folder and "one folder per game" are checked.
#   PS1 - DuckStation's memory card folder, and its card type (one card per game by title, by serial, or shared) set to
#     the kind of cards in the Retro Cloud folder.
#   GameCube - Dolphin's slot A set to a GCI folder when the Retro Cloud folder holds .gci saves.
#   PS2 - PCSX2's memory card folder, and its slot 1 card set to one that's in the Retro Cloud folder.
# 3DS, Wii, Wii U, Switch, PSP and Xbox 360 saves go by the game's ID, not its file: nothing to match there.
# Nothing changes until you say yes to the list. Settings files are backed up beside them; an open emulator is left
# alone (and its consoles' saves aren't renamed).
#
# For checking it elsewhere: RC_MSG_TEST=1, RC_MSG_ST_HOME (Syncthing's settings folder), RC_MSG_ROOTS (where emulators
# and games are looked for), RC_MSG_DOCS, RC_MSG_YES (1 = say yes, 0 = no), RC_MSG_REPORT (where the results go).
$ErrorActionPreference = 'Stop'
$Test = $env:RC_MSG_TEST -eq '1'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Docs = if ($env:RC_MSG_DOCS) { $env:RC_MSG_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$Results = New-Object System.Collections.ArrayList
function Note($what, $result, $detail) { [void]$Results.Add([pscustomobject]@{ What = $what; Result = $result; Detail = $detail }) }
$Plan = New-Object System.Collections.ArrayList   # what would change: @{ What; Text; Do; Args }, done once it's agreed
function Plan($what, $text, [scriptblock]$do, $arg) { [void]$Plan.Add([pscustomobject]@{ What = $what; Text = $text; Do = $do; Args = $arg }) }

Add-Type @'
using System; using System.IO; using System.Security.Cryptography; using System.Text;
public static class N64 {
  // Project64's name for a copy of a game: the MD5 of the ROM as it holds it (32-bit words swapped), whichever
  // way round the file is.
  public static string Md5(string path) {
    byte[] b = File.ReadAllBytes(path);
    if (b.Length < 0x40) return null;
    uint m = (uint)(b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]);
    int n = b.Length & ~3;
    if (m == 0x80371240) { for (int i = 0; i < n; i += 4) { byte t = b[i]; b[i] = b[i + 3]; b[i + 3] = t; t = b[i + 1]; b[i + 1] = b[i + 2]; b[i + 2] = t; } }
    else if (m == 0x37804012) { for (int i = 0; i < n; i += 4) { byte t = b[i]; b[i] = b[i + 2]; b[i + 2] = t; t = b[i + 1]; b[i + 1] = b[i + 3]; b[i + 3] = t; } }
    else if (m != 0x40123780) return null;
    using (var md5 = MD5.Create()) { var h = md5.ComputeHash(b); var s = new StringBuilder(); foreach (var x in h) s.Append(x.ToString("X2")); return s.ToString(); }
  }
  // The game's name from its header (as Project64 trims it).
  public static string Name(string path) {
    byte[] b = new byte[0x40];
    using (var f = File.OpenRead(path)) { if (f.Read(b, 0, 0x40) < 0x40) return null; }
    uint m = (uint)(b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]);
    byte[] z = new byte[0x40];
    for (int i = 0; i < 0x40; i++) {
      if (m == 0x80371240) z[i] = b[i];
      else if (m == 0x37804012) z[i] = b[i ^ 1];
      else if (m == 0x40123780) z[i] = b[(i & ~3) + 3 - (i & 3)];
      else return null;
    }
    return Encoding.ASCII.GetString(z, 0x20, 20).TrimEnd(' ', '\0');
  }
}
'@

# ---------------------------------------------------------------- settings files (INI-style), as in the other Toolbox scripts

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
    if ($text -eq $ini.Original) { return }
    Copy-Item -LiteralPath $ini.Path -Destination "$($ini.Path).before-save-match-$Stamp" -Force
    [IO.File]::WriteAllText($ini.Path, $text, (New-Object Text.UTF8Encoding($false)))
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
function Key-Rx($key) { return '^\s*' + [regex]::Escape($key) + '\s*=\s*(.*)$' }
function Unquote($v) { if ($null -eq $v) { return $null }; return ($v.Trim() -replace '^"(.*)"$', '$1') }
# $section $null: a file without sections (RetroArch, melonDS 0.9).
function Get-Value($ini, $section, $key) {
    $rx = Key-Rx $key
    if ($null -eq $section) { foreach ($l in $ini.Lines) { if ($l -match $rx) { return (Unquote $Matches[1]) } }; return $null }
    $s = Find-Section $ini $section
    if (-not $s) { return $null }
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { return (Unquote $Matches[1]) } }
    return $null
}
function Set-Key($ini, $section, $key, $value, $sep = '=') {
    $rx = Key-Rx $key
    $line = "$key$sep$value"
    if ($null -eq $section) {
        for ($i = 0; $i -lt $ini.Lines.Count; $i++) { if ($ini.Lines[$i] -match $rx) { $ini.Lines[$i] = $line; return } }
        $ini.Lines.Add($line); return
    }
    $s = Find-Section $ini $section
    if (-not $s) {
        $L = $ini.Lines
        while ($L.Count -and $L[$L.Count - 1].Trim() -eq '') { $L.RemoveAt($L.Count - 1) }
        if ($L.Count) { $L.Add('') }
        $L.Add("[$section]"); $L.Add($line); $L.Add(''); return
    }
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { $ini.Lines[$i] = $line; return } }
    $e = $s[1]
    while ($e - 1 -gt $s[0] -and $ini.Lines[$e - 1].Trim() -eq '') { $e-- }
    $ini.Lines.Insert($e, $line)
}

function Same($a, $b) {
    if (-not $a -or -not $b) { return $false }
    try { return ([IO.Path]::GetFullPath($a).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath($b).TrimEnd('\', '/')) } catch { return $false }
}
function Resolve-In($base, $p) {
    if (-not $p) { return $null }
    $p = $p -replace '/', '\'
    if ($p.StartsWith(':\')) { $p = $p.Substring(2) }   # RetroArch's ":\saves": beside retroarch.exe
    if ([IO.Path]::IsPathRooted($p)) { return $p }
    return (Join-Path $base $p)
}

# ---------------------------------------------------------------- the Retro Cloud folders here

$Consoles = [ordered]@{
    'gb' = @{ Name = 'GB'; Exts = @('.gb'); Save = '.sav'; Twins = @('.srm', '.rtc'); Emus = @('VBA-M', 'mGBA') }
    'gbc' = @{ Name = 'GBC'; Exts = @('.gbc'); Save = '.sav'; Twins = @('.srm', '.rtc'); Emus = @('VBA-M', 'mGBA') }
    'gba' = @{ Name = 'GBA'; Exts = @('.gba'); Save = '.sav'; Twins = @('.srm', '.rtc'); Emus = @('VBA-M', 'mGBA') }
    'ds' = @{ Name = 'DS'; Exts = @('.nds'); Save = '.sav'; Twins = @('.dsv', '.rtc'); Emus = @('melonDS') }
    'nes' = @{ Name = 'NES'; Exts = @('.nes'); Save = '.srm'; Twins = @('.sav', '.rtc'); Emus = @('RetroArch') }
    'snes' = @{ Name = 'SNES'; Exts = @('.sfc', '.smc'); Save = '.srm'; Twins = @('.sav', '.rtc'); Emus = @('RetroArch') }
    'sms' = @{ Name = 'Master System'; Exts = @('.sms'); Save = '.srm'; Twins = @('.sav', '.rtc'); Emus = @('RetroArch') }
    'gg' = @{ Name = 'Game Gear'; Exts = @('.gg'); Save = '.srm'; Twins = @('.sav', '.rtc'); Emus = @('RetroArch') }
    'md' = @{ Name = 'Mega Drive'; Exts = @('.md', '.gen', '.smd'); Save = '.srm'; Twins = @('.sav', '.rtc'); Emus = @('RetroArch') }
    'n64' = @{ Name = 'N64'; Exts = @('.z64', '.n64', '.v64') }
}
$ByID = @('3ds', 'wii', 'wiiu', 'switch', 'psp', 'x360')

function Find-StHome {
    if ($env:RC_MSG_ST_HOME) { return $env:RC_MSG_ST_HOME }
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
# Each console's Retro Cloud folder: console -> path. The ROMs folder too.
function Cloud-Folders {
    $h = Find-StHome
    if (-not $h) { throw "Syncthing isn't set up on this PC (no settings found). Install it and add Retro Cloud from the dashboard first." }
    [xml]$x = [IO.File]::ReadAllText((Join-Path $h 'config.xml'))
    $out = @{ Folders = @{}; Roms = @(); Loose = @() }
    foreach ($f in @($x.configuration.folder)) {
        if (-not $f) { continue }
        $id = [string]$f.id; $path = [string]$f.path
        if ($id -like 'roms-*') { if ($path) { $out.Roms += $path }; continue }
        if ($id -notmatch '^([a-z0-9]+)-') { continue }
        $c = $Matches[1]
        if (-not $path -or -not [IO.Path]::IsPathRooted($path)) { $out.Loose += $(if ($f.label) { [string]$f.label } else { $id }); continue }
        $out.Folders[$c] = $path
    }
    return $out
}

# ---------------------------------------------------------------- emulators and games on this PC (one walk)

$ExeNames = [ordered]@{
    'visualboyadvance-m.exe' = 'VBA-M'; 'mgba.exe' = 'mGBA'; 'melonds.exe' = 'melonDS'; 'retroarch.exe' = 'RetroArch'
    'project64.exe' = 'Project64'; 'duckstation*.exe' = 'DuckStation'; 'pcsx2*.exe' = 'PCSX2'; 'dolphin.exe' = 'Dolphin'
}
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer',
    '.stversions', 'steamapps', 'textures', 'cheats', 'screenshots')
$ExtConsole = @{}
foreach ($c in $Consoles.Keys) { foreach ($e in $Consoles[$c].Exts) { $ExtConsole[$e] = $c } }

function Find-Things($extra) {
    $roots = @()
    if ($env:RC_MSG_ROOTS) { $roots = @($env:RC_MSG_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 6 } }) }
    else {
        foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $roots += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
        foreach ($p in @($env:USERPROFILE, $env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'),
                         (Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), $Docs)) { if ($p) { $roots += @{ Path = $p; Depth = 5 } } }
    }
    foreach ($r in $extra) { if ($r) { $roots = @(@{ Path = $r; Depth = 3 }) + $roots } }
    $exes = @{}; $games = @{}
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
                if ($n.EndsWith('.exe')) {
                    foreach ($pat in $ExeNames.Keys) { if ($n -like $pat) { $e = $ExeNames[$pat]; if (-not $exes.ContainsKey($e)) { $exes[$e] = @() }; if ($exes[$e] -notcontains $f.FullName) { $exes[$e] += $f.FullName } } }
                    continue
                }
                $c = $ExtConsole[$f.Extension.ToLowerInvariant()]
                if ($c) { if (-not $games.ContainsKey($c)) { $games[$c] = @() }; if ($games[$c] -notcontains $f.FullName) { $games[$c] += $f.FullName } }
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
    return @{ Exes = $exes; Games = $games }
}
function Exes($emu) { if ($script:Found.Exes.ContainsKey($emu)) { return @($script:Found.Exes[$emu]) } else { return @() } }
function Games($c) { if ($script:Found.Games.ContainsKey($c)) { return @($script:Found.Games[$c]) } else { return @() } }
function Is-Open($exe) {
    if ($Test) { return $false }
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) { try { if ($p.Path -and $p.Path -ieq $exe) { return $true } } catch { } }
    return $false
}

# ---------------------------------------------------------------- where a name-matched emulator saves a game

# Each emulator's settings: where the file is, its save-folder setting now, and how to change it.
function Emu-Configs($emu) {
    $out = @()
    foreach ($exe in (Exes $emu)) {
        $dir = Split-Path -Parent $exe
        $cfg = switch ($emu) {
            'VBA-M' { @((Join-Path $dir 'vbam.ini'), (Join-Path $env:APPDATA 'visualboyadvance-m\vbam.ini'), (Join-Path $env:LOCALAPPDATA 'visualboyadvance-m\vbam.ini')) }
            'mGBA' { if (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) { @((Join-Path $dir 'config.ini')) } else { @((Join-Path $env:APPDATA 'mGBA\config.ini')) } }
            'melonDS' { @((Join-Path $dir 'portable\melonDS.toml'), (Join-Path $dir 'melonDS.toml'), (Join-Path $env:LOCALAPPDATA 'melonDS\melonDS.toml'), (Join-Path $env:APPDATA 'melonDS\melonDS.toml'), (Join-Path $dir 'melonDS.ini')) }
            'RetroArch' { @((Join-Path $dir 'retroarch.cfg')) }
        }
        $cfg = @($cfg | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1)[0]
        if (-not $cfg) { Note $emu 'Skipped' "It hasn't made its settings yet (never opened?), so it's left as it is ($dir)."; continue }
        if (@($out | Where-Object { $_.Cfg -ieq $cfg }).Count) { continue }
        $ini = Read-Ini $cfg
        $s = @{ Dir = $null; Sort = $false; Unknown = $false }
        switch ($emu) {
            'VBA-M' { $v = Get-Value $ini 'General' 'BatteryDir'; if ($v) { $s.Dir = Resolve-In $dir $v } }
            'mGBA' { $v = Get-Value $ini 'ports.qt' 'savegamePath'; if ($v) { $s.Dir = Resolve-In $dir $v } }
            'melonDS' { $v = if ($cfg -like '*.toml') { Get-Value $ini 'Instance0' 'SaveFilePath' } else { Get-Value $ini $null 'SaveFilePath' }; if ($v) { $s.Dir = Resolve-In $dir $v } }
            'RetroArch' {
                $v = Get-Value $ini $null 'savefile_directory'
                if ((Get-Value $ini $null 'savefiles_in_content_dir') -ne 'true' -and $v -and $v -ne 'default') { $s.Dir = Resolve-In $dir $v }
                $s.Sort = (Get-Value $ini $null 'sort_savefiles_by_content_enable') -eq 'true'
                $s.Unknown = (Get-Value $ini $null 'sort_savefiles_enable') -eq 'true'   # a folder per core: which core isn't known here
            }
        }
        $out += [pscustomobject]@{ Emu = $emu; Exe = $exe; Dir = $dir; Cfg = $cfg; Ini = $ini; Now = $s }
    }
    return $out
}
# The games of a console that have been played: a save of it beside it, in its Retro Cloud folder (by name, or a name a
# little different), or where an emulator saves now. Copies of games never played (in a patches folder, say) don't count.
function Played($c, $cloud) {
    if ($script:PlayedCache.ContainsKey($c)) { return $script:PlayedCache[$c] }
    $info = $Consoles[$c]; $F = $cloud.Folders[$c]
    $exts = @($info.Save) + @($info.Twins)
    $names = @{}; $keys = @{}
    $bases = @{}; foreach ($g in (Games $c)) { $bases[[IO.Path]::GetFileNameWithoutExtension($g).ToLowerInvariant()] = $true }
    if ($F -and (Test-Path -LiteralPath $F)) {
        foreach ($f in @(Get-ChildItem -LiteralPath $F -File -ErrorAction SilentlyContinue)) {
            if ((Is-Junk $f.Name) -or $exts -notcontains $f.Extension.ToLowerInvariant()) { continue }
            $names[$f.BaseName.ToLowerInvariant()] = $true
            if ($bases.ContainsKey($f.BaseName.ToLowerInvariant())) { continue }   # its own game is here: no one else's
            $k = Name-Key $f.BaseName; if ($k) { $keys[$k] = $true }
        }
    }
    $dirs = @()
    foreach ($e in $script:Configs) { if ($info.Emus -contains $e.Emu -and $e.Now.Dir) { $dirs += $e.Now.Dir } }
    $out = @(foreach ($g in (Games $c)) {
        $b = [IO.Path]::GetFileNameWithoutExtension($g)
        $hit = $names.ContainsKey($b.ToLowerInvariant()) -or $keys.ContainsKey((Name-Key $b))
        if (-not $hit) { foreach ($d in @(Split-Path -Parent $g) + $dirs) { foreach ($x in $exts) { if (Test-Path -LiteralPath (Join-Path $d ($b + $x))) { $hit = $true; break } }; if ($hit) { break } } }
        if ($hit) { $g }
    })
    $script:PlayedCache[$c] = $out
    return $out
}
# The played games (by name: other copies of a game don't matter once one finds its save) whose saves a setting puts
# in their own console's Retro Cloud folder.
function Game-Id($c, $g) { return "$c|" + [IO.Path]::GetFileNameWithoutExtension($g).ToLowerInvariant() }
function Right-Under($s, $mine, $cloud) {
    $r = @()
    foreach ($c in $mine) { foreach ($g in (Played $c $cloud)) { if (Same (Save-Dir $g $s) $cloud.Folders[$c]) { $id = Game-Id $c $g; if ($r -notcontains $id) { $r += $id } } } }
    return , $r
}
function Save-Dir($game, $s) {
    $base = if ($s.Dir) { $s.Dir } else { Split-Path -Parent $game }
    if ($s.Sort) { $base = Join-Path $base (Split-Path -Leaf (Split-Path -Parent $game)) }
    return $base
}
function Show-Setting($s) { if (-not $s.Dir) { return 'beside each game' } elseif ($s.Sort) { return "$($s.Dir) (a folder per game folder)" } else { return $s.Dir } }
function Set-SaveDir($e, $s) {
    $i = $e.Ini
    switch ($e.Emu) {
        'VBA-M' { Set-Key $i 'General' 'BatteryDir' $(if ($s.Dir) { $s.Dir } else { '' }) }
        'mGBA' { Set-Key $i 'ports.qt' 'savegamePath' $(if ($s.Dir) { $s.Dir } else { '' }) }
        'melonDS' {
            if ($e.Cfg -like '*.toml') { Set-Key $i 'Instance0' 'SaveFilePath' ('"' + $(if ($s.Dir) { $s.Dir -replace '\\', '/' } else { '' }) + '"') ' = ' }
            else { Set-Key $i $null 'SaveFilePath' $(if ($s.Dir) { $s.Dir } else { '' }) }
        }
        'RetroArch' {
            Set-Key $i $null 'savefiles_in_content_dir' $(if ($s.Dir) { '"false"' } else { '"true"' }) ' = '
            if ($s.Dir) { Set-Key $i $null 'savefile_directory' ('"' + $s.Dir + '"') ' = ' }
            Set-Key $i $null 'sort_savefiles_by_content_enable' '"false"' ' = '
            Set-Key $i $null 'sort_savefiles_enable' '"false"' ' = '
        }
    }
    Save-Ini $i
}

# A game's name with the bits that differ between a save and its game taken out (as the folder check has it).
function Name-Key($name) {
    $s = $name.ToLowerInvariant().Normalize([Text.NormalizationForm]::FormD) -replace '\p{Mn}', ''
    $s = $s -replace '\([^)]*\)|\[[^\]]*\]', ' ' -replace '^\s*\d+\s*-\s*', ' ' -replace '[^a-z0-9 ]', ' '
    $s = $s -replace '\b(pokemon|version|the|edition)\b', ' '
    return ($s -replace '\s+', '')
}
function Is-Junk($name) { return ($name -like '*.sync-conflict-*' -or $name -like '~syncthing~*' -or $name -like '.syncthing.*' -or $name -like '.st*') }

# ---------------------------------------------------------------- name-matched consoles

function Check-Named($cloud) {
    $here = @($Consoles.Keys | Where-Object { $Consoles[$_].Save -and $cloud.Folders.ContainsKey($_) })
    if (-not $here.Count) { return }
    $allBases = @{}
    foreach ($c in $Consoles.Keys) { foreach ($g in (Games $c)) { $allBases[[IO.Path]::GetFileNameWithoutExtension($g).ToLowerInvariant()] = $true } }
    $final = @{}   # console -> its played games whose saves go to its Retro Cloud folder under the settings decided here
    $script:PlayedCache = @{}
    $script:Configs = @()
    foreach ($emu in @('VBA-M', 'mGBA', 'melonDS', 'RetroArch')) {
        if (@($here | Where-Object { $Consoles[$_].Emus -contains $emu }).Count) { $script:Configs += @(Emu-Configs $emu) }
    }
    foreach ($emu in @('VBA-M', 'mGBA', 'melonDS', 'RetroArch')) {
        $mine = @($here | Where-Object { $Consoles[$_].Emus -contains $emu })
        if (-not $mine.Count -or -not (Exes $emu).Count) { continue }
        foreach ($e in @($script:Configs | Where-Object { $_.Emu -eq $emu })) {
            $open = Is-Open $e.Exe
            $best = $e.Now
            if ($e.Now.Unknown) {
                # Its saves are in a folder per core: changing that would hide the ones already there.
                Note $emu 'Needs you' "RetroArch keeps saves in a folder per core (Settings > Saving > Sort saves into folders by core name), so this can't tell where they go: ask your Retro Cloud admin."
                continue
            }
            # The setting that puts the most of this PC's games' saves in their own console's Retro Cloud folder, without
            # moving any that are right now (one save folder can't always suit every console: then it's said, not changed).
            $cands = @(@{ Dir = $null; Sort = $false; Unknown = $false })
            foreach ($c in $mine) { $cands += @{ Dir = $cloud.Folders[$c]; Sort = $false; Unknown = $false } }
            $now = Right-Under $e.Now $mine $cloud
            $bestN = $now.Count
            foreach ($s in $cands) {
                $r = Right-Under $s $mine $cloud
                if ($r.Count -gt $bestN -and -not @($now | Where-Object { $r -notcontains $_ }).Count) { $best = $s; $bestN = $r.Count }
            }
            if (-not [object]::ReferenceEquals($best, $e.Now)) {
                if ($open) { Note $emu 'Needs you' "$emu is open: close it and run this again (its save folder needs changing: $($e.Cfg))."; $best = $e.Now }
                else {
                    # Saves it already has where it saves now go with it (unless the new place has that game's save).
                    $copies = @()
                    $right = Right-Under $best $mine $cloud
                    foreach ($c in $mine) { foreach ($g in (Played $c $cloud)) {
                        if ($now -contains (Game-Id $c $g) -or $right -notcontains (Game-Id $c $g)) { continue }   # only games this change brings in
                        $b = [IO.Path]::GetFileNameWithoutExtension($g)
                        foreach ($x in @($Consoles[$c].Save) + @($Consoles[$c].Twins)) {
                            $from = Join-Path (Save-Dir $g $e.Now) ($b + $x); $to = Join-Path (Save-Dir $g $best) ($b + $x)
                            if ((Test-Path -LiteralPath $from) -and -not (Test-Path -LiteralPath $to) -and -not (Same $from $to) -and -not (@($copies | Where-Object { $_.To -ieq $to }).Count)) {
                                $copies += [pscustomobject]@{ From = $from; To = $to }
                            }
                        } } }
                    $more = if ($copies.Count) { "; $($copies.Count) save file(s) it has now copied there" } else { '' }
                    Plan $emu "$emu saves: $(Show-Setting $e.Now) -> $(Show-Setting $best)$more ($($e.Cfg))" {
                        param($a)
                        foreach ($cp in $a.Copies) { New-Item -ItemType Directory -Force -Path (Split-Path -Parent $cp.To) | Out-Null; Copy-Item -LiteralPath $cp.From -Destination $cp.To }
                        Set-SaveDir $a.E $a.S
                    } @{ E = $e; S = $best; Copies = $copies }
                }
            }
            foreach ($c in $mine) {
                $games = @(Played $c $cloud)
                if (-not $games.Count) { continue }
                $rightIds = Right-Under $best @($c) $cloud
                $away = @($games | Where-Object { $rightIds -notcontains (Game-Id $c $_) } | Sort-Object { [IO.Path]::GetFileName($_) } -Unique)
                if (-not $final.ContainsKey($c)) { $final[$c] = @() }
                $final[$c] += @($games | Where-Object { Same (Save-Dir $_ $best) $cloud.Folders[$c] })
                if ($away.Count) {
                    $eg = ($away | Select-Object -First 3 | ForEach-Object { $_ }) -join '; '
                    $F = $cloud.Folders[$c]
                    $what = if (-not $best.Dir -and @(Games $c | Where-Object { Same (Split-Path -Parent $_) $F }).Count) {
                        "$emu saves beside each game, and your other $($Consoles[$c].Name) games are in $($F): move these there, then run this again."
                    } else { "$emu has one save folder for all its consoles, so this can't be fixed by its settings alone: ask your Retro Cloud admin." }
                    $same = @($Results | Where-Object { $_.What -like "$($Consoles[$c].Name) in *" -and $_.Detail -like "*: $eg. *" })[0]
                    if ($same) { $first = ($same.What -split ' in ', 2)[1]; $same.What += ", $emu"; $same.Detail = $same.Detail.Replace("$first saves beside each game", "$first and $emu save beside each game") }   # the same games in another emulator: one line
                    else { Note "$($Consoles[$c].Name) in $emu" 'Needs you' ("$($away.Count) played game(s) save outside the Retro Cloud $($Consoles[$c].Name) folder ($F), so they don't sync: $eg. $what") }
                }
            }
            if ($open) { foreach ($c in $mine) { $script:Busy[$c] = $emu } }
        }
    }
    # Saves named a little differently from their game: renamed to the game's name (twins with them).
    foreach ($c in $here) {
        $F = $cloud.Folders[$c]; $info = $Consoles[$c]
        if (-not (Test-Path -LiteralPath $F) -or -not $final.ContainsKey($c)) { continue }
        if ($script:Busy.ContainsKey($c)) { Note $info.Name 'Needs you' "$($script:Busy[$c]) is open: close it and run this again to check its saves' names."; continue }
        $games = @($final[$c] | Sort-Object -Unique)
        $n = 0
        foreach ($sv in @(Get-ChildItem -LiteralPath $F -File -Filter "*$($info.Save)" -ErrorAction SilentlyContinue)) {
            if ((Is-Junk $sv.Name) -or $allBases.ContainsKey($sv.BaseName.ToLowerInvariant())) { continue }
            $k = Name-Key $sv.BaseName
            if (-not $k) { continue }
            $m = @($games | Where-Object { (Name-Key ([IO.Path]::GetFileNameWithoutExtension($_))) -eq $k } | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_) } | Sort-Object -Unique)
            if ($m.Count -ne 1) { continue }
            $new = $m[0]
            if (Test-Path -LiteralPath (Join-Path $F ($new + $info.Save))) { continue }
            Plan $info.Name "$($info.Name): $($sv.Name) -> $new$($info.Save) (its game's name)" {
                param($a)
                foreach ($x in $a.Exts) {
                    $from = Join-Path $a.Dir ($a.Old + $x); $to = Join-Path $a.Dir ($a.New + $x)
                    if ((Test-Path -LiteralPath $from) -and -not (Test-Path -LiteralPath $to)) { Rename-Item -LiteralPath $from -NewName ($a.New + $x) }
                }
            } @{ Dir = $F; Old = $sv.BaseName; New = $new; Exts = @($info.Save) + @($info.Twins) }
            $n++
        }
        if (-not $n -and -not @($Results | Where-Object { $_.What -like "$($info.Name) in *" }).Count) { Note $info.Name 'OK' "Saves match this PC's games ($F)." }
    }
}

# ---------------------------------------------------------------- N64: Project64

function Check-N64($cloud) {
    $F = $cloud.Folders['n64']
    if (-not $F -or -not (Exes 'Project64').Count) { return }
    foreach ($exe in (Exes 'Project64')) {
        $dir = Split-Path -Parent $exe
        $cfgPath = Join-Path $dir 'Config\Project64.cfg'
        if (-not (Test-Path -LiteralPath $cfgPath)) { Note 'N64' 'Needs you' "Open Project64 once and close it, then run this again ($dir)."; continue }
        if (Is-Open $exe) { Note 'N64' 'Needs you' 'Project64 is open: close it and run this again.'; continue }
        $ini = Read-Ini $cfgPath
        $saveDir = if ((Get-Value $ini 'Native Save Directory' 'Use Selected') -eq '1') { Resolve-In $dir (Get-Value $ini 'Native Save Directory' 'Directory') } else { Join-Path $dir 'Save' }
        $change = @()
        if (-not (Same $saveDir $F)) {
            if ((Test-Path -LiteralPath $saveDir) -and @(Get-ChildItem -LiteralPath $saveDir -Force -ErrorAction SilentlyContinue).Count) {
                Note 'N64' 'Needs you' "Project64 at $dir keeps its own saves ($saveDir), so they don't sync with Retro Cloud ($F). Left as it is: ask your Retro Cloud admin if they should."
                continue
            }
            $change += "save folder $saveDir -> $F"
        }
        if ((Get-Value $ini 'Settings' 'Unique Game Dir') -eq '0') { $change += 'one folder per game, as the Retro Cloud folder has them' }
        if ($change.Count) {
            $own = Same (Join-Path $dir 'Save') $F   # its own Save folder: just stop using another
            Plan 'N64' "Project64: $($change -join '; ') ($cfgPath)" {
                param($a)
                if ($a.SetDir) {
                    if ($a.Own) { Set-Key $a.Ini 'Native Save Directory' 'Use Selected' '0' }
                    else { Set-Key $a.Ini 'Native Save Directory' 'Use Selected' '1'; Set-Key $a.Ini 'Native Save Directory' 'Directory' ($a.F.TrimEnd('\') + '\') }
                }
                Set-Key $a.Ini 'Settings' 'Unique Game Dir' '1'
                Save-Ini $a.Ini
            } @{ Ini = $ini; F = $F; Own = $own; SetDir = -not (Same $saveDir $F) }
        }
    }
    if (-not (Test-Path -LiteralPath $F)) { return }
    $folders = @(Get-ChildItem -LiteralPath $F -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^(.+)-([0-9A-F]{32})$' })
    # Every copy (dump) of each game here, by the name Project64 gives it.
    $byName = @{}
    foreach ($g in (Games 'n64')) {
        $name = try { [N64]::Name($g) } catch { $null }
        if (-not $name) { continue }
        $k = $name.ToUpperInvariant()
        if (-not $byName.ContainsKey($k)) { $byName[$k] = @() }
        $byName[$k] += [pscustomobject]@{ Name = $name; Path = $g }
    }
    foreach ($k in $byName.Keys) {
        $same = @($folders | Where-Object { $_.Name.Substring(0, $_.Name.Length - 33).ToUpperInvariant() -eq $k })
        if (-not $same.Count) { continue }   # no save of it yet
        $copies = @($byName[$k] | ForEach-Object { [pscustomobject]@{ Name = $_.Name; Path = $_.Path; Want = "$($_.Name)-$([N64]::Md5($_.Path))" } })
        if (@($copies | Where-Object { $w = $_.Want; @($same | Where-Object { $_.Name -ieq $w }).Count }).Count) { continue }   # a copy here already finds its save
        $leaf = ($copies | ForEach-Object { Split-Path -Leaf $_.Path }) -join ', '
        if ($same.Count -gt 1 -or $copies.Count -gt 1) {
            Note 'N64' 'Needs you' "$leaf : the save$(if ($same.Count -gt 1) { 's' }) ($(($same.Name) -join ', ')) $(if ($same.Count -gt 1) { 'were' } else { 'was' }) made with another copy of the game, and which copy here should have it isn't clear: ask your Retro Cloud admin."
            continue
        }
        Plan 'N64' "N64: $($same[0].Name) -> $($copies[0].Want) (made with another copy of $leaf; Project64 looks for this copy's folder)" {
            param($a) Rename-Item -LiteralPath $a.From -NewName $a.To
        } @{ From = $same[0].FullName; To = $copies[0].Want }
    }
    if (-not @($Plan | Where-Object { $_.What -eq 'N64' }).Count -and -not @($Results | Where-Object { $_.What -eq 'N64' }).Count) { Note 'N64' 'OK' "Project64's saves match this PC's games ($F)." }
}

# ---------------------------------------------------------------- PS1: DuckStation

function Has-Saves($dir, $filter) {
    return ($dir -and (Test-Path -LiteralPath $dir) -and [bool](Get-ChildItem -LiteralPath $dir -Filter $filter -ErrorAction SilentlyContinue | Select-Object -First 1))
}
function Data-Dir($exe, $marks, $fallbacks) {
    $dir = Split-Path -Parent $exe
    foreach ($m in $marks) { if (Test-Path -LiteralPath (Join-Path $dir $m)) { return $dir } }
    foreach ($f in $fallbacks) { if ($f -and (Test-Path -LiteralPath $f)) { return $f } }
    return $null
}
function Check-PS1($cloud) {
    $F = $cloud.Folders['ps1']
    if (-not $F -or -not (Exes 'DuckStation').Count) { return }
    $cards = @(if (Test-Path -LiteralPath $F) { Get-ChildItem -LiteralPath $F -File -Filter '*.mcd' -ErrorAction SilentlyContinue | Where-Object { -not (Is-Junk $_.Name) } })
    $kinds = @{ Shared = 0; PerGame = 0; PerGameTitle = 0 }
    foreach ($c in $cards) {
        if ($c.Name -match '^shared_card_\d+\.mcd$') { $kinds.Shared++ } elseif ($c.Name -match '^[A-Z]{4}-\d{5}_\d+\.mcd$') { $kinds.PerGame++ } else { $kinds.PerGameTitle++ }
    }
    $want = if ($cards.Count) { ($kinds.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 1).Key } else { $null }
    foreach ($exe in (Exes 'DuckStation')) {
        $data = Data-Dir $exe @('portable.txt', 'settings.ini') @((Join-Path $Docs 'DuckStation'), (Join-Path $env:LOCALAPPDATA 'DuckStation'))
        $cfg = if ($data) { Join-Path $data 'settings.ini' } else { $null }
        if (-not $cfg -or -not (Test-Path -LiteralPath $cfg)) { Note 'PS1' 'Needs you' "Open DuckStation once and close it, then run this again ($(Split-Path -Parent $exe))."; continue }
        if (Is-Open $exe) { Note 'PS1' 'Needs you' 'DuckStation is open: close it and run this again.'; continue }
        $ini = Read-Ini $cfg
        $dirNow = Resolve-In $data $(if ($v = Get-Value $ini 'MemoryCards' 'Directory') { $v } else { 'memcards' })
        $type = Get-Value $ini 'MemoryCards' 'Card1Type'
        if (-not $type) { $type = 'PerGameTitle' }
        $change = @()
        if (-not (Same $dirNow $F)) {
            if (Has-Saves $dirNow '*.mcd') { Note 'PS1' 'Needs you' "DuckStation keeps its own memory cards ($dirNow), so they don't sync with Retro Cloud ($F). Left as it is: ask your Retro Cloud admin if they should."; continue }
            $change += "memory card folder $dirNow -> $F"
        }
        $typeOk = (-not $want) -or ($type -eq $want) -or ($want -eq 'PerGameTitle' -and $type -eq 'PerGameFileTitle')
        if (-not $typeOk) { $change += "slot 1 card: $type -> $want (the kind of cards in the Retro Cloud folder)" }
        if ($change.Count) {
            Plan 'PS1' "DuckStation: $($change -join '; ') ($cfg)" {
                param($a)
                if ($a.SetDir) { Set-Key $a.Ini 'MemoryCards' 'Directory' $a.F ' = ' }
                if ($a.SetType) { Set-Key $a.Ini 'MemoryCards' 'Card1Type' $a.Want ' = ' }
                Save-Ini $a.Ini
            } @{ Ini = $ini; F = $F; SetDir = -not (Same $dirNow $F); SetType = -not $typeOk; Want = $want }
        } else { Note 'PS1' 'OK' "DuckStation uses the Retro Cloud memory cards ($F)." }
    }
}

# ---------------------------------------------------------------- GameCube: Dolphin

function Check-GC($cloud) {
    $F = $cloud.Folders['gc']
    if (-not $F -or -not (Exes 'Dolphin').Count -or -not (Test-Path -LiteralPath $F)) { return }
    $gci = [bool](Get-ChildItem -LiteralPath $F -Recurse -File -Filter '*.gci' -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $gci) { return }
    foreach ($exe in (Exes 'Dolphin')) {
        $dir = Split-Path -Parent $exe
        $user = if (Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) { Join-Path $dir 'User' } else {
            @((Join-Path $env:APPDATA 'Dolphin Emulator'), (Join-Path $Docs 'Dolphin Emulator')) | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'Config\Dolphin.ini') } | Select-Object -First 1 }
        $cfg = if ($user) { Join-Path $user 'Config\Dolphin.ini' } else { $null }
        if (-not $cfg -or -not (Test-Path -LiteralPath $cfg)) { Note 'GameCube' 'Needs you' "Open Dolphin once and close it, then run this again ($dir)."; continue }
        if (Is-Open $exe) { Note 'GameCube' 'Needs you' 'Dolphin is open: close it and run this again.'; continue }
        $ini = Read-Ini $cfg
        $slot = Get-Value $ini 'Core' 'SlotA'
        $over = Get-Value $ini 'Core' 'GCIFolderAPathOverride'
        $change = @()
        if ($slot -and $slot -ne '8') { $change += 'slot A: a memory card file -> a GCI folder (the Retro Cloud folder holds one save file per game)' }
        if ($over) { $change += "slot A's own folder ($over) cleared, so it uses the Retro Cloud one" }
        if ($change.Count) {
            Plan 'GameCube' "Dolphin: $($change -join '; ') ($cfg)" {
                param($a) Set-Key $a.Ini 'Core' 'SlotA' '8' ' = '; if ($a.Over) { Set-Key $a.Ini 'Core' 'GCIFolderAPathOverride' '' ' = ' }; Save-Ini $a.Ini
            } @{ Ini = $ini; Over = [bool]$over }
        } else { Note 'GameCube' 'OK' 'Dolphin''s slot A is a GCI folder, as the Retro Cloud saves are.' }
        if (-not (Same (Join-Path $user 'GC') $F)) { Note 'GameCube' 'Needs you' "Dolphin keeps GameCube saves in $(Join-Path $user 'GC'), but the Retro Cloud folder is $($F): run Retro Cloud folder check." }
    }
}

# ---------------------------------------------------------------- PS2: PCSX2

function Check-PS2($cloud) {
    $F = $cloud.Folders['ps2']
    if (-not $F -or -not (Exes 'PCSX2').Count) { return }
    $cards = @(if (Test-Path -LiteralPath $F) { Get-ChildItem -LiteralPath $F -Filter '*.ps2' -ErrorAction SilentlyContinue | Where-Object { -not (Is-Junk $_.Name) } | ForEach-Object { $_.Name } })
    foreach ($exe in (Exes 'PCSX2')) {
        $data = Data-Dir $exe @('portable.ini', 'portable.txt') @((Join-Path $Docs 'PCSX2'))
        $cfg = if ($data) { Join-Path $data 'inis\PCSX2.ini' } else { $null }
        if (-not $cfg -or -not (Test-Path -LiteralPath $cfg)) { Note 'PS2' 'Needs you' "Open PCSX2 once and close it, then run this again ($(Split-Path -Parent $exe))."; continue }
        if (Is-Open $exe) { Note 'PS2' 'Needs you' 'PCSX2 is open: close it and run this again.'; continue }
        $ini = Read-Ini $cfg
        $dirNow = Resolve-In $data $(if ($v = Get-Value $ini 'Folders' 'MemoryCards') { $v } else { 'memcards' })
        $card = Get-Value $ini 'MemoryCards' 'Slot1_Filename'
        $on = (Get-Value $ini 'MemoryCards' 'Slot1_Enable') -ne 'false'
        $change = @()
        if (-not (Same $dirNow $F)) {
            if (Has-Saves $dirNow '*.ps2') { Note 'PS2' 'Needs you' "PCSX2 keeps its own memory cards ($dirNow), so they don't sync with Retro Cloud ($F). Left as it is: ask your Retro Cloud admin if they should."; continue }
            $change += "memory card folder $dirNow -> $F"
        }
        $pick = $null
        if ($cards.Count -and (($cards -notcontains $card) -or -not $on)) {
            $pick = if ($cards -contains 'Mcd001.ps2') { 'Mcd001.ps2' } elseif ($cards.Count -eq 1) { $cards[0] } else { $null }
            if ($pick) { $change += "slot 1 card: $(if ($on) { $card } else { 'off' }) -> $pick (in the Retro Cloud folder)" }
            else { Note 'PS2' 'Needs you' "Slot 1's card ($card) isn't one of the Retro Cloud cards ($($cards -join ', ')): pick yours in PCSX2's Memory Cards settings." }
        }
        if ($change.Count) {
            Plan 'PS2' "PCSX2: $($change -join '; ') ($cfg)" {
                param($a)
                if ($a.SetDir) { Set-Key $a.Ini 'Folders' 'MemoryCards' $a.F ' = ' }
                if ($a.Pick) { Set-Key $a.Ini 'MemoryCards' 'Slot1_Enable' 'true' ' = '; Set-Key $a.Ini 'MemoryCards' 'Slot1_Filename' $a.Pick ' = ' }
                Save-Ini $a.Ini
            } @{ Ini = $ini; F = $F; SetDir = -not (Same $dirNow $F); Pick = $pick }
        } elseif ($cards.Count) { Note 'PS2' 'OK' "PCSX2 uses the Retro Cloud memory cards ($F)." }
    }
}

# ---------------------------------------------------------------- run

try {
    Write-Host ''
    Write-Host '  Retro Cloud: match saves to games' -ForegroundColor Cyan
    Write-Host '  Checks each console''s saves are named and placed so this PC''s emulators find them.'
    Write-Host '  Close your emulators first. Nothing changes until you say yes.'
    Write-Host ''
    $cloud = Cloud-Folders
    if ($cloud.Loose.Count) { Note 'Retro Cloud folders' 'Needs you' "These have no proper place on this PC: $($cloud.Loose -join ', '). Run Retro Cloud folder check first." }
    if (-not $cloud.Folders.Count) { throw 'No Retro Cloud console folders on this PC yet. Run Retro Cloud folder check first.' }
    Write-Host '  Looking for emulators and games on this PC (this takes a moment)...'
    $extra = @($cloud.Roms) + @($cloud.Folders.Values)
    $script:Found = Find-Things $extra
    $script:Busy = @{}
    foreach ($step in @('Check-Named', 'Check-N64', 'Check-PS1', 'Check-GC', 'Check-PS2')) {
        try { & $step $cloud } catch { Note $step.Substring(6) 'Problem' ("Couldn't be checked, so nothing was changed: $($_.Exception.Message)" + $(if ($Test) { ' @ ' + $_.InvocationInfo.PositionMessage } else { '' })) }
    }
    $idOnly = @($ByID | Where-Object { $cloud.Folders.ContainsKey($_) })
    if ($idOnly.Count) { Note 'Others' 'OK' "$(($idOnly | ForEach-Object { $_.ToUpperInvariant() }) -join ', '): saves go by the game's ID, so there's nothing to match." }

    if ($Plan.Count) {
        Write-Host ''
        Write-Host '  To fix:' -ForegroundColor Yellow
        foreach ($p in $Plan) { Write-Host "   - $($p.Text)" }
        Write-Host ''
        Write-Host '  Renamed saves sync to your other devices with their new name. Settings files are backed up first.' -ForegroundColor DarkGray
        $yes = if ($Test) { $env:RC_MSG_YES -eq '1' } else { (Read-Host '  Make these changes? (Y/N)').Trim() -match '^(y|yes)$' }
        foreach ($p in $Plan) {
            if (-not $yes) { Note $p.What 'Not changed' $p.Text; continue }
            try { & $p.Do $p.Args; Note $p.What 'Fixed' $p.Text } catch { Note $p.What 'Problem' "$($p.Text): $($_.Exception.Message)" }
        }
    }
    Write-Host ''
    foreach ($r in $Results) {
        $colour = switch ($r.Result) { 'OK' { 'Green' } 'Fixed' { 'Cyan' } 'Not changed' { 'Gray' } 'Skipped' { 'DarkGray' } 'Problem' { 'Red' } default { 'Yellow' } }
        Write-Host ('  {0,-22} {1,-11} {2}' -f $r.What, $r.Result, $r.Detail) -ForegroundColor $colour
    }
    Write-Host ''; Write-Host '  Done.' -ForegroundColor Cyan; Write-Host ''
    if ($Test) { $Results | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath $env:RC_MSG_REPORT -Encoding utf8 }
} catch {
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Yellow
    if ($Test) { @([pscustomobject]@{ What = 'run'; Result = 'Stopped'; Detail = $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage }) | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_MSG_REPORT -Encoding utf8 }
    exit 1
}
