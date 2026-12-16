@echo off
:: Puts the BIOS files from the Toolbox's BIOS zips into every emulator on this PC that uses them (download the zips first)
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_BIOS_TEST pause
exit /b
##PS##
# Retro Cloud BIOS installer. Takes the BIOS zips from the dashboard's Toolbox (PlayStation, PlayStation 2, DS and DSi,
# Switch keys and firmware) from wherever they were saved (Downloads, Desktop, Documents, or beside this file) and puts
# each file where each emulator on this PC looks for it:
#   PlayStation    -> DuckStation's BIOS folder (the one it's set to use), RetroArch's system folder (scph5500/1/2)
#   PlayStation 2  -> PCSX2's BIOS folder; picked as its BIOS if none is chosen yet
#   DS / DSi       -> melonDS (a bios folder beside its settings, its BIOS paths set, external BIOS switched on),
#                     RetroArch's system folder (for its melonDS core)
#   Switch         -> Ryujinx's keys (system folder) and firmware (installed as Ryujinx's own Install Firmware does)
# It only ever adds: a file already there is left as it is, and so are keys or firmware Ryujinx already has (they may be
# newer than these). An emulator that's open is skipped. Settings files changed are backed up beside them.
#
# For checking it elsewhere: RC_BIOS_TEST=1, RC_BIOS_SOURCES (folder with the zips), RC_BIOS_ROOTS / RC_BIOS_DOCS
# (where emulators are looked for), RC_BIOS_REPORT (where the results go).
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$Test = $env:RC_BIOS_TEST -eq '1'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Docs = if ($env:RC_BIOS_DOCS) { $env:RC_BIOS_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$Results = New-Object System.Collections.ArrayList
function Note($what, $result, $detail) { [void]$Results.Add([pscustomobject]@{ What = $what; Result = $result; Detail = $detail }) }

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
    Copy-Item -LiteralPath $ini.Path -Destination "$($ini.Path).before-bios-$Stamp" -Force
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
function Set-Key($ini, $section, $key, $value, $sep = ' = ') {
    $s = Ensure-Section $ini $section
    $rx = Key-Rx $key
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { $ini.Lines[$i] = "$key$sep$value"; return } }
    $e = $s[1]
    while ($e - 1 -gt $s[0] -and $ini.Lines[$e - 1].Trim() -eq '') { $e-- }
    $ini.Lines.Insert($e, "$key$sep$value")
}
# A file without sections (melonDS 0.9): key=value anywhere.
function Set-Flat($ini, $key, $value) {
    $rx = Key-Rx $key
    for ($i = 0; $i -lt $ini.Lines.Count; $i++) { if ($ini.Lines[$i] -match $rx) { $ini.Lines[$i] = "$key=$value"; return } }
    $ini.Lines.Add("$key=$value")
}
function Get-Flat($ini, $key) { $rx = Key-Rx $key; foreach ($l in $ini.Lines) { if ($l -match $rx) { return $Matches[1].Trim() } }; return $null }
function Unquote($v) { if ($null -eq $v) { return $null }; return ($v.Trim() -replace '^["'']|["'']$', '') }

# ---------------------------------------------------------------- the zips

$Kinds = [ordered]@{
    'PS1' = @{ Name = 'PlayStation BIOS'; Pattern = 'PlayStation BIOS*.zip'; Probe = 'scph5501.bin' }
    'PS2' = @{ Name = 'PlayStation 2 BIOS'; Pattern = 'PlayStation 2 BIOS*.zip'; Probe = '*.BIN' }
    'DS' = @{ Name = 'Nintendo DS and DSi BIOS and firmware'; Pattern = 'Nintendo DS and DSi BIOS*.zip'; Probe = 'bios7.bin' }
    'SwitchKeys' = @{ Name = 'Switch keys (prod.keys and title.keys)'; Pattern = 'Switch keys*.zip'; Probe = 'prod.keys' }
    'Firmware' = @{ Name = 'Switch firmware'; Pattern = 'Switch firmware*.zip'; Probe = '*.nca' }
}

function Find-Zips {
    $dirs = @()
    if ($env:RC_BIOS_SOURCES) { $dirs += $env:RC_BIOS_SOURCES }
    else {
        if ($env:RC_SELF) { $dirs += (Split-Path -Parent $env:RC_SELF) }
        $dirs += @((Join-Path $env:USERPROFILE 'Downloads'), (Join-Path $env:USERPROFILE 'Desktop'), $Docs)
    }
    $found = @{}
    foreach ($k in $Kinds.Keys) {
        $best = $null
        foreach ($d in $dirs) {
            if (-not $d -or -not (Test-Path -LiteralPath $d)) { continue }
            foreach ($f in (Get-ChildItem -LiteralPath $d -Filter $Kinds[$k].Pattern -File -ErrorAction SilentlyContinue)) {
                if ($k -eq 'PS1' -and $f.Name -like 'PlayStation 2*') { continue }
                if (-not $best -or $f.LastWriteTime -gt $best.LastWriteTime) { $best = $f }
            }
        }
        if ($best) {
            try {
                $z = [IO.Compression.ZipFile]::OpenRead($best.FullName)
                $ok = @($z.Entries | Where-Object { $_.Name -like $Kinds[$k].Probe }).Count -gt 0
                $z.Dispose()
                if ($ok) { $found[$k] = $best.FullName } else { Note $Kinds[$k].Name 'Skipped' "$($best.Name) isn't the right zip (download it again from the Toolbox)." }
            } catch { Note $Kinds[$k].Name 'Skipped' "$($best.Name) can't be opened (download it again from the Toolbox)." }
        }
    }
    return $found
}

# Copies the zip's files (those $pick lets through, under the names $rename gives) into a folder, adding only what's
# missing. Returns @{ Added; Had; Clash } (a file there already with other contents is left: Clash).
function Put-Files($zipPath, $dest, [scriptblock]$pick, [hashtable]$rename = @{}) {
    $r = @{ Added = 0; Had = 0; Clash = @() }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $z = [IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        foreach ($e in $z.Entries) {
            if (-not $e.Name -or -not (& $pick $e.Name)) { continue }
            $name = if ($rename.ContainsKey($e.Name)) { $rename[$e.Name] } else { $e.Name }
            $target = Join-Path $dest $name
            if (Test-Path -LiteralPath $target) {
                if ((Get-Item -LiteralPath $target).Length -eq $e.Length) { $r.Had++ } else { $r.Clash += $name }
                continue
            }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $target, $false)
            $r.Added++
        }
    } finally { $z.Dispose() }
    return $r
}
function Say-Put($what, $where, $r) {
    $line = if ($r.Added) { "$($r.Added) file(s) added to $where" } else { "Already there ($where)" }
    if ($r.Clash.Count) { $line += "; left as they were (different files with the same name): $($r.Clash -join ', ')" }
    Note $what $(if ($r.Added) { 'Installed' } else { 'Already there' }) $line
}

# ---------------------------------------------------------------- finding the emulators (as in the other Toolbox scripts)

$ExeNames = [ordered]@{ 'retroarch.exe' = 'RetroArch'; 'duckstation*.exe' = 'DuckStation'; 'pcsx2*.exe' = 'PCSX2'; 'melonds.exe' = 'melonDS'; 'ryujinx.exe' = 'Ryujinx' }
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer')
function Find-Emulators {
    $roots = @()
    if ($env:RC_BIOS_ROOTS) { $roots = @($env:RC_BIOS_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 5 } }) }
    else {
        foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $roots += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
        foreach ($p in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'), (Join-Path $env:USERPROFILE 'scoop\apps'),
                         (Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), $Docs)) { if ($p) { $roots += @{ Path = $p; Depth = 5 } } }
    }
    $found = @{}; $seen = @{}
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
function Is-Running($exe) {
    if ($Test) { return $false }
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) { try { if ($p.Path -and ($p.Path -ieq $exe)) { return $true } } catch { } }
    return $false
}
$Done = @{}
function First-Time($path) {
    $k = [IO.Path]::GetFullPath($path).ToLowerInvariant()
    if ($Done.ContainsKey($k)) { return $false }
    $Done[$k] = $true; return $true
}
# A folder as an emulator's setting gives it: absolute, or inside its own settings folder.
function Resolve-In($root, $value, $default) {
    $v = Unquote $value
    if (-not $v) { $v = $default }
    if ([IO.Path]::IsPathRooted($v)) { return $v }
    return (Join-Path $root $v)
}

# ---------------------------------------------------------------- each emulator

function Do-DuckStation($zip) {
    foreach ($exe in (Exes 'DuckStation')) {
        if (Is-Running $exe) { Note 'DuckStation' 'Skipped' 'It is open: close it and run this again.'; continue }
        $dir = Split-Path -Parent $exe
        $root = if ((Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) -or (Test-Path -LiteralPath (Join-Path $dir 'settings.ini'))) { $dir }
                elseif (Test-Path -LiteralPath (Join-Path $Docs 'DuckStation')) { Join-Path $Docs 'DuckStation' }
                else { Join-Path $env:LOCALAPPDATA 'DuckStation' }
        $ini = Join-Path $root 'settings.ini'
        $search = if (Test-Path -LiteralPath $ini) { Get-Value (Read-Ini $ini) 'BIOS' 'SearchDirectory' } else { $null }
        $bios = Resolve-In $root $search 'bios'
        if (-not (First-Time $bios)) { continue }
        Say-Put 'PlayStation BIOS -> DuckStation' $bios (Put-Files $zip $bios { param($n) $n -like '*.bin' })
    }
}

function Do-PCSX2($zip) {
    foreach ($exe in (Exes 'PCSX2')) {
        if (Is-Running $exe) { Note 'PCSX2' 'Skipped' 'It is open: close it and run this again.'; continue }
        $dir = Split-Path -Parent $exe
        $root = Join-Path $Docs 'PCSX2'
        $pt = Join-Path $dir 'portable.txt'
        if (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) { $root = $dir }
        elseif (Test-Path -LiteralPath $pt) { $sub = ([IO.File]::ReadAllText($pt)).Trim(); $root = if ($sub) { Join-Path $dir $sub } else { $dir } }
        $iniPath = Join-Path $root 'inis\PCSX2.ini'
        $ini = if (Test-Path -LiteralPath $iniPath) { Read-Ini $iniPath } else { $null }
        $bios = Resolve-In $root $(if ($ini) { Get-Value $ini 'Folders' 'Bios' } else { $null }) 'bios'
        if (-not (First-Time $bios)) { continue }
        $r = Put-Files $zip $bios { param($n) $true }
        Say-Put 'PlayStation 2 BIOS -> PCSX2' $bios $r
        if ($ini) {
            $chosen = Get-Value $ini 'Filenames' 'BIOS'
            if (-not $chosen -or -not (Test-Path -LiteralPath (Join-Path $bios $chosen))) {
                $z = [IO.Compression.ZipFile]::OpenRead($zip)
                $main = @($z.Entries | Where-Object { $_.Name -like '*.BIN' } | Select-Object -First 1)
                $z.Dispose()
                if ($main.Count) { Set-Key $ini 'Filenames' 'BIOS' $main[0].Name; Save-Ini $ini; Note 'PCSX2' 'Installed' "$($main[0].Name) picked as its BIOS." }
            }
        }
    }
}

function Do-RetroArch($zips) {
    foreach ($exe in (Exes 'RetroArch')) {
        if (Is-Running $exe) { Note 'RetroArch' 'Skipped' 'It is open: close it and run this again.'; continue }
        $dir = Split-Path -Parent $exe
        $cfg = Join-Path $dir 'retroarch.cfg'
        if (-not (Test-Path -LiteralPath $cfg)) { $cfg = Join-Path $env:APPDATA 'retroarch.cfg' }
        $sys = $null
        if (Test-Path -LiteralPath $cfg) { foreach ($l in [IO.File]::ReadAllLines($cfg)) { if ($l -match '^\s*system_directory\s*=\s*"?([^"]*)"?') { $sys = $Matches[1] } } }
        if (-not $sys -or $sys -eq 'default') { $sys = ':\system' }
        if ($sys.StartsWith(':')) { $sys = Join-Path $dir $sys.Substring(1).TrimStart('\', '/') }
        if (-not (First-Time $sys)) { continue }
        if ($zips.PS1) { Say-Put 'PlayStation BIOS -> RetroArch' $sys (Put-Files $zips.PS1 $sys { param($n) $n -in @('scph5500.bin', 'scph5501.bin', 'scph5502.bin') }) }
        if ($zips.DS) { Say-Put 'DS BIOS -> RetroArch' $sys (Put-Files $zips.DS $sys { param($n) $true }) }
    }
}

function Do-Melon($zip) {
    foreach ($exe in (Exes 'melonDS')) {
        if (Is-Running $exe) { Note 'melonDS' 'Skipped' 'It is open: close it and run this again.'; continue }
        $dir = Split-Path -Parent $exe
        $file = $null
        foreach ($c in @((Join-Path $dir 'portable\melonDS.toml'), (Join-Path $dir 'melonDS.toml'), (Join-Path $env:LOCALAPPDATA 'melonDS\melonDS.toml'),
                         (Join-Path $env:APPDATA 'melonDS\melonDS.toml'), (Join-Path $dir 'melonDS.ini'))) { if (Test-Path -LiteralPath $c) { $file = $c; break } }
        if (-not $file) { Note 'melonDS' 'Skipped' 'Open melonDS once and close it, then run this again (it hasn''t made its settings yet).'; continue }
        if (-not (First-Time $file)) { continue }
        $bios = Join-Path (Split-Path -Parent $file) 'bios'
        $r = Put-Files $zip $bios { param($n) $true }
        Say-Put 'DS BIOS -> melonDS' $bios $r
        $ini = Read-Ini $file
        $p = @{}
        foreach ($n in @('bios9.bin', 'bios7.bin', 'firmware.bin', 'dsi_bios9.bin', 'dsi_bios7.bin', 'dsi_firmware.bin', 'dsi_nand.bin')) { $p[$n] = Join-Path $bios $n }
        $missing = @($p.Keys | Where-Object { -not (Test-Path -LiteralPath $p[$_]) })
        if ($file -like '*.toml') {
            $q = { param($v) '"' + ($v -replace '\\', '/' -replace '"', '\"') + '"' }   # a TOML string (forward slashes: no escapes needed)
            $set = { param($sec, $key, $name) $cur = Unquote (Get-Value $ini $sec $key); if (-not $cur -or -not (Test-Path -LiteralPath $cur)) { if (Test-Path -LiteralPath $p[$name]) { Set-Key $ini $sec $key (& $q $p[$name]) } } }
            & $set 'DS' 'BIOS9Path' 'bios9.bin'; & $set 'DS' 'BIOS7Path' 'bios7.bin'; & $set 'DS' 'FirmwarePath' 'firmware.bin'
            & $set 'DSi' 'BIOS9Path' 'dsi_bios9.bin'; & $set 'DSi' 'BIOS7Path' 'dsi_bios7.bin'; & $set 'DSi' 'FirmwarePath' 'dsi_firmware.bin'; & $set 'DSi' 'NANDPath' 'dsi_nand.bin'
            if (-not ($missing -contains 'bios9.bin' -or $missing -contains 'bios7.bin')) { Set-Key $ini 'Emu' 'ExternalBIOSEnable' 'true' }
        } else {
            foreach ($kv in @(@('BIOS9Path', 'bios9.bin'), @('BIOS7Path', 'bios7.bin'), @('FirmwarePath', 'firmware.bin'), @('DSiBIOS9Path', 'dsi_bios9.bin'),
                              @('DSiBIOS7Path', 'dsi_bios7.bin'), @('DSiFirmwarePath', 'dsi_firmware.bin'), @('DSiNANDPath', 'dsi_nand.bin'))) {
                $cur = Get-Flat $ini $kv[0]
                if ((-not $cur -or -not (Test-Path -LiteralPath $cur)) -and (Test-Path -LiteralPath $p[$kv[1]])) { Set-Flat $ini $kv[0] $p[$kv[1]] }
            }
            if (-not ($missing -contains 'bios9.bin' -or $missing -contains 'bios7.bin')) { Set-Flat $ini 'ExternalBIOSEnable' '1' }
        }
        Save-Ini $ini
        Note 'melonDS' 'Installed' 'Its BIOS paths point at them, and it uses them (Config > Emu settings: "Use external BIOS/firmware files").'
    }
}

function Do-Ryujinx($zips) {
    foreach ($exe in (Exes 'Ryujinx')) {
        if (Is-Running $exe) { Note 'Ryujinx' 'Skipped' 'It is open: close it and run this again.'; continue }
        $dir = Split-Path -Parent $exe
        $base = if (Test-Path -LiteralPath (Join-Path $dir 'portable')) { Join-Path $dir 'portable' } else { Join-Path $env:APPDATA 'Ryujinx' }
        if (-not (First-Time $base)) { continue }
        if ($zips.SwitchKeys) {
            $sysDir = Join-Path $base 'system'
            $had = @('prod.keys', 'title.keys' | Where-Object { Test-Path -LiteralPath (Join-Path $sysDir $_) })
            if ($had -contains 'prod.keys') { Note 'Switch keys -> Ryujinx' 'Already there' "It has its own keys ($sysDir): left as they are." }
            else { Say-Put 'Switch keys -> Ryujinx' $sysDir (Put-Files $zips.SwitchKeys $sysDir { param($n) $n -in @('prod.keys', 'title.keys') }) }
        }
        if ($zips.Firmware) {
            # Installed the way Ryujinx's Install Firmware does: each NCA as a folder of its own, the file inside named 00.
            $reg = Join-Path $base 'bis\system\Contents\registered'
            $have = @(Get-ChildItem -LiteralPath $reg -ErrorAction SilentlyContinue).Count
            if ($have) { Note 'Switch firmware -> Ryujinx' 'Already there' "It has firmware installed already ($have parts): left as it is. To change it, use Ryujinx's Actions > Install Firmware." }
            else {
                $part = "$reg.rc-part"
                if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Recurse -Force }
                New-Item -ItemType Directory -Force -Path $part | Out-Null
                $z = [IO.Compression.ZipFile]::OpenRead($zips.Firmware)
                $n = 0
                try {
                    foreach ($e in $z.Entries) {
                        if ($e.Name -notlike '*.nca') { continue }
                        $folder = Join-Path $part ($e.Name -replace '\.cnmt\.nca$', '.nca')
                        New-Item -ItemType Directory -Force -Path $folder | Out-Null
                        [IO.Compression.ZipFileExtensions]::ExtractToFile($e, (Join-Path $folder '00'), $false)
                        $n++
                    }
                } finally { $z.Dispose() }
                if (Test-Path -LiteralPath $reg) { Remove-Item -LiteralPath $reg -Force -Recurse }   # it was empty
                Move-Item -LiteralPath $part -Destination $reg
                Note 'Switch firmware -> Ryujinx' 'Installed' "$n parts installed ($reg). Ryujinx shows its version under Help > About, or at the bottom of its window."
            }
        }
    }
}

# ---------------------------------------------------------------- run

try {
    Write-Host ''
    Write-Host '  Retro Cloud BIOS installer' -ForegroundColor Cyan
    Write-Host '  Puts the BIOS files from the Toolbox''s zips into every emulator on this PC that uses them.'
    Write-Host '  Close your emulators first (an open one is skipped). It only adds: nothing already there is replaced.'
    Write-Host ''
    $zips = Find-Zips
    if (-not $zips.Count) {
        throw "No BIOS zips found. On the dashboard's Toolbox, download the ones you need (BIOS files, Nintendo Switch) into your Downloads folder, then run this again."
    }
    Write-Host ('  Using: ' + (($zips.Values | ForEach-Object { Split-Path -Leaf $_ }) -join ', '))
    Write-Host '  Looking for emulators (this takes a moment)...'
    $script:Found = Find-Emulators
    $steps = @()
    if ($zips.PS1) { $steps += { Do-DuckStation $zips.PS1 } }
    if ($zips.PS2) { $steps += { Do-PCSX2 $zips.PS2 } }
    if ($zips.DS) { $steps += { Do-Melon $zips.DS } }
    if ($zips.PS1 -or $zips.DS) { $steps += { Do-RetroArch $zips } }
    if ($zips.SwitchKeys -or $zips.Firmware) { $steps += { Do-Ryujinx $zips } }
    foreach ($s in $steps) { try { & $s } catch { Note 'An emulator' 'Problem' "Something went wrong, so it was left as it was: $($_.Exception.Message)" } }
    $uses = @{ 'PS1' = @('DuckStation', 'RetroArch'); 'PS2' = @('PCSX2'); 'DS' = @('melonDS', 'RetroArch'); 'SwitchKeys' = @('Ryujinx'); 'Firmware' = @('Ryujinx') }
    foreach ($k in $zips.Keys) {
        if (-not @($uses[$k] | Where-Object { $script:Found.ContainsKey($_) }).Count) { Note $Kinds[$k].Name 'Not used here' "No $($uses[$k] -join ' or ') on this PC." }
    }
    $notGot = @($Kinds.Keys | Where-Object { -not $zips.ContainsKey($_) } | ForEach-Object { $Kinds[$_].Name })
    Write-Host ''
    foreach ($r in $Results) {
        $colour = switch ($r.Result) { 'Installed' { 'Green' } 'Already there' { 'Green' } 'Problem' { 'Red' } 'Not used here' { 'DarkGray' } default { 'Yellow' } }
        Write-Host ('  {0,-34} {1,-14} {2}' -f $r.What, $r.Result, $r.Detail) -ForegroundColor $colour
    }
    if ($notGot.Count) { Write-Host ''; Write-Host ('  Not downloaded (skipped): ' + ($notGot -join ', ')) -ForegroundColor DarkGray }
    Write-Host ''; Write-Host '  Done.' -ForegroundColor Cyan; Write-Host ''
    if ($Test) { $Results | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath $env:RC_BIOS_REPORT -Encoding utf8 }
} catch {
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Yellow
    if ($Test) { @([pscustomobject]@{ What = 'run'; Result = 'Stopped'; Detail = $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage }) | ConvertTo-Json -Compress | Out-File -FilePath $env:RC_BIOS_REPORT -Encoding utf8 }
    exit 1
}
