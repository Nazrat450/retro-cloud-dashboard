@echo off
:: Sets up an Xbox controller as player 1 in every emulator it finds on this PC (close the emulators first)
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_PAD_TEST pause
exit /b
##PS##
# Retro Cloud: Xbox controller setup. Finds the emulators on this PC and gives each one an Xbox controller as player 1,
# so nobody has to map buttons in every emulator. It keeps keyboard keys wherever the emulator allows both, backs up
# every file before changing it (<file>.before-xbox-<date>), skips an emulator that's open or that it can't find, and
# leaves alone one that already has a controller set up (unless asked to replace it).
#
# The formats come from each emulator's own source code (checked November 2026). Emulators that already work with an
# Xbox controller out of the box (RetroArch, VisualBoyAdvance-M, PPSSPP, Xenia) are only checked.
#
# For checking it on another machine: RC_PAD_TEST=1 asks nothing, RC_PAD_MODE=replace replaces existing setups,
# RC_PAD_ROOTS (;-separated) is where to look for emulators, RC_PAD_DOCS stands in for Documents.
$ErrorActionPreference = 'Stop'
$Test = $env:RC_PAD_TEST -eq '1'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Docs = if ($env:RC_PAD_DOCS) { $env:RC_PAD_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$Results = New-Object System.Collections.ArrayList
$Changed = New-Object System.Collections.ArrayList

function Note($emu, $where, $result, $detail) {
    [void]$Results.Add([pscustomobject]@{ Emulator = $emu; Where = $where; Result = $result; Detail = $detail })
}

# ---------------------------------------------------------------- files: read, back up, write (UTF-8, no BOM)

function Read-Ini($path) {
    $text = [IO.File]::ReadAllText($path)
    if ($text.Length -and [int]$text[0] -eq 0xFEFF) { $text = $text.Substring(1) }
    $nl = if ($text -match "`r`n") { "`r`n" } else { "`n" }
    $list = New-Object 'System.Collections.Generic.List[string]'
    foreach ($line in ($text -split "`r?`n")) { $list.Add($line) }
    return [pscustomobject]@{ Path = $path; Lines = $list; Nl = $nl; Original = $text }
}

function New-Ini($path, $nl = "`r`n") {
    $list = New-Object 'System.Collections.Generic.List[string]'
    return [pscustomobject]@{ Path = $path; Lines = $list; Nl = $nl; Original = $null }
}

function Save-Text($path, $text, $original) {
    if ($null -ne $original -and $text -eq $original) { return $false }
    if (Test-Path -LiteralPath $path) {
        Copy-Item -LiteralPath $path -Destination "$path.before-xbox-$Stamp" -Force
    } else {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
    }
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
    [void]$Changed.Add($path)
    return $true
}

function Save-Ini($ini) {
    $text = ($ini.Lines -join $ini.Nl)
    if ($null -eq $ini.Original -and -not $text.EndsWith($ini.Nl)) { $text += $ini.Nl }
    return (Save-Text $ini.Path $text $ini.Original)
}

# ---------------------------------------------------------------- INI-style files: [section] then key = value lines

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
    $L.Add("[$name]")
    $L.Add('')
    return , @(($L.Count - 2), $L.Count)
}

function Key-Rx($key) { return '^\s*' + [regex]::Escape($key) + '\s*=\s*(.*)$' }

# Every value of a key in a section (some emulators list a key more than once: each is another binding).
function Get-Values($ini, $section, $key) {
    $s = Find-Section $ini $section
    if (-not $s) { return @() }
    $rx = Key-Rx $key
    $out = @()
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { $out += $Matches[1].Trim() } }
    return $out
}

function Get-Value($ini, $section, $key) {
    $v = @(Get-Values $ini $section $key)
    if ($v.Count) { return $v[0] } else { return $null }
}

# Where a new line goes in a section: after its last non-blank line.
function Section-Tail($ini, $s) {
    $e = $s[1]
    while ($e - 1 -gt $s[0] -and $ini.Lines[$e - 1].Trim() -eq '') { $e-- }
    return $e
}

# One value for the key: the first line is changed, any repeats taken out; added at the end of the section if missing.
function Set-Key($ini, $section, $key, $value, $sep = ' = ') {
    $s = Ensure-Section $ini $section
    $rx = Key-Rx $key
    $hits = @()
    for ($i = $s[0] + 1; $i -lt $s[1]; $i++) { if ($ini.Lines[$i] -match $rx) { $hits += $i } }
    if ($hits.Count) {
        $ini.Lines[$hits[0]] = "$key$sep$value"
        for ($k = $hits.Count - 1; $k -ge 1; $k--) { $ini.Lines.RemoveAt($hits[$k]) }
    } else {
        $ini.Lines.Insert((Section-Tail $ini $s), "$key$sep$value")
    }
}

# Another line for the key (kept beside the ones already there).
function Add-Key($ini, $section, $key, $value, $sep = ' = ') {
    $s = Ensure-Section $ini $section
    $ini.Lines.Insert((Section-Tail $ini $s), "$key$sep$value")
}

# Takes out the key's lines whose value matches $pattern (or every line of it, with no pattern).
function Remove-Key($ini, $section, $key, $pattern = $null) {
    $s = Find-Section $ini $section
    if (-not $s) { return }
    $rx = Key-Rx $key
    for ($i = $s[1] - 1; $i -gt $s[0]; $i--) {
        if ($ini.Lines[$i] -match $rx -and ($null -eq $pattern -or $Matches[1].Trim() -match $pattern)) { $ini.Lines.RemoveAt($i) }
    }
}

function Section-Names($ini) {
    $out = @()
    foreach ($l in $ini.Lines) { if ($l.Trim() -match '^\[([^\[\]]+)\]$') { $out += $Matches[1] } }
    return $out
}

# ---------------------------------------------------------------- finding the emulators

$ExeNames = [ordered]@{
    'retroarch.exe' = 'RetroArch'; 'visualboyadvance-m.exe' = 'VBA-M'; 'mgba.exe' = 'mGBA'; 'melonds.exe' = 'melonDS'
    'duckstation*.exe' = 'DuckStation'; 'pcsx2*.exe' = 'PCSX2'; 'ppssppwindows*.exe' = 'PPSSPP'; 'project64.exe' = 'Project64'
    'azahar.exe' = 'Azahar'; 'citra-qt.exe' = 'Citra'; 'dolphin.exe' = 'Dolphin'; 'cemu.exe' = 'Cemu'; 'ryujinx.exe' = 'Ryujinx'
    'xenia.exe' = 'Xenia'; 'xenia_canary.exe' = 'Xenia'
}
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer')

function Search-Roots {
    if ($env:RC_PAD_ROOTS) { return @($env:RC_PAD_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 5 } }) }
    $r = @()
    foreach ($d in [IO.DriveInfo]::GetDrives()) { if ($d.DriveType -eq 'Fixed' -and $d.IsReady) { $r += @{ Path = $d.RootDirectory.FullName; Depth = 4 } } }
    foreach ($p in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs'), (Join-Path $env:USERPROFILE 'scoop\apps'))) {
        if ($p) { $r += @{ Path = $p; Depth = 4 } }
    }
    foreach ($p in @((Join-Path $env:USERPROFILE 'Desktop'), (Join-Path $env:USERPROFILE 'Downloads'), $Docs)) { if ($p) { $r += @{ Path = $p; Depth = 5 } } }
    return , $r
}

function Find-Emulators {
    $found = [ordered]@{}
    $seen = @{}
    foreach ($root in (Search-Roots)) {
        if (-not (Test-Path -LiteralPath $root.Path)) { continue }
        $stack = New-Object System.Collections.Stack
        $stack.Push(@{ Dir = (New-Object IO.DirectoryInfo($root.Path)); Depth = 0 })
        while ($stack.Count) {
            $at = $stack.Pop()
            $key = $at.Dir.FullName.ToLowerInvariant()
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            try { $files = $at.Dir.GetFiles('*.exe') } catch { continue }
            foreach ($f in $files) {
                foreach ($pat in $ExeNames.Keys) {
                    if ($f.Name -like $pat) {
                        $emu = $ExeNames[$pat]
                        if (-not $found.Contains($emu)) { $found[$emu] = New-Object System.Collections.ArrayList }
                        if (-not $found[$emu].Contains($f.FullName)) { [void]$found[$emu].Add($f.FullName) }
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

function Exes($emu) { if ($script:Found.Contains($emu)) { return @($script:Found[$emu]) } else { return @() } }

function Is-Running($exe, $name) {
    if ($Test) { return $false }
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) {
        try {
            if ($exe -and $p.Path -and ($p.Path -ieq $exe)) { return $true }
            if (-not $exe -and $name -and ($p.ProcessName -like $name)) { return $true }
        } catch { }
    }
    return $false
}

# Each config folder is handled once, however many of its exes (or old copies) were found.
$Done = @{}
function First-Time($path) {
    $k = [IO.Path]::GetFullPath($path).ToLowerInvariant()
    if ($Done.ContainsKey($k)) { return $false }
    $Done[$k] = $true
    return $true
}

# Whether this emulator's existing controller setup is left as it is.
$Replace = $false

# ---------------------------------------------------------------- the emulators

$PadPattern = '^(SDL|XInput|DInput)-\d'

# DuckStation and PCSX2 share their input code: the same key names, "SDL-0/..." bindings, a key repeated for each extra binding.
$PsBindings = [ordered]@{
    'Up' = 'SDL-0/DPadUp'; 'Down' = 'SDL-0/DPadDown'; 'Left' = 'SDL-0/DPadLeft'; 'Right' = 'SDL-0/DPadRight'
    'Cross' = 'SDL-0/A'; 'Circle' = 'SDL-0/B'; 'Square' = 'SDL-0/X'; 'Triangle' = 'SDL-0/Y'
    'Select' = 'SDL-0/Back'; 'Start' = 'SDL-0/Start'; 'Analog' = 'SDL-0/Guide'
    'L1' = 'SDL-0/LeftShoulder'; 'R1' = 'SDL-0/RightShoulder'; 'L2' = 'SDL-0/+LeftTrigger'; 'R2' = 'SDL-0/+RightTrigger'
    'L3' = 'SDL-0/LeftStick'; 'R3' = 'SDL-0/RightStick'
    'LUp' = 'SDL-0/-LeftY'; 'LDown' = 'SDL-0/+LeftY'; 'LLeft' = 'SDL-0/-LeftX'; 'LRight' = 'SDL-0/+LeftX'
    'RUp' = 'SDL-0/-RightY'; 'RDown' = 'SDL-0/+RightY'; 'RLeft' = 'SDL-0/-RightX'; 'RRight' = 'SDL-0/+RightX'
    'LargeMotor' = 'SDL-0/LargeMotor'; 'SmallMotor' = 'SDL-0/SmallMotor'
}

function Setup-PsPad($emu, $file, $type) {
    if (-not (Test-Path -LiteralPath $file)) { Note $emu $file 'Skipped' "Open $emu once and close it, then run this again (it hasn't made its settings yet)."; return }
    $ini = Read-Ini $file
    $hasPad = @(foreach ($k in $PsBindings.Keys) { Get-Values $ini 'Pad1' $k } ) -match $PadPattern
    if ($hasPad.Count -and -not $Replace) { Note $emu $file 'Already set up' 'Player 1 already has a controller: left as it is.'; return }
    Set-Key $ini 'InputSources' 'SDL' 'true'
    Set-Key $ini 'Pad1' 'Type' $type
    foreach ($k in $PsBindings.Keys) {
        Remove-Key $ini 'Pad1' $k $PadPattern            # an old controller binding goes; keyboard keys stay
        Add-Key $ini 'Pad1' $k $PsBindings[$k]
    }
    [void](Save-Ini $ini)
    Note $emu $file 'Set up' 'Player 1: the Xbox controller (keyboard keys kept).'
}

function Do-DuckStation {
    foreach ($exe in (Exes 'DuckStation')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'DuckStation' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $root = if ((Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) -or (Test-Path -LiteralPath (Join-Path $dir 'settings.ini'))) { $dir }
                elseif (Test-Path -LiteralPath (Join-Path $Docs 'DuckStation')) { Join-Path $Docs 'DuckStation' }
                else { Join-Path $env:LOCALAPPDATA 'DuckStation' }
        $file = Join-Path $root 'settings.ini'
        if (First-Time $file) { Setup-PsPad 'DuckStation' $file 'AnalogController' }
    }
}

function Do-PCSX2 {
    foreach ($exe in (Exes 'PCSX2')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'PCSX2' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $root = Join-Path $Docs 'PCSX2'
        $pt = Join-Path $dir 'portable.txt'
        if (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) { $root = $dir }
        elseif (Test-Path -LiteralPath $pt) {
            $sub = ([IO.File]::ReadAllText($pt)).Trim()
            $root = if ($sub) { Join-Path $dir $sub } else { $dir }
        }
        $file = Join-Path $root 'inis\PCSX2.ini'
        if (First-Time $file) { Setup-PsPad 'PCSX2' $file 'DualShock2' }
    }
}

function Do-Dolphin {
    $dirs = @()
    foreach ($exe in (Exes 'Dolphin')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'Dolphin' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $user = $null
        $reg = Get-ItemProperty 'HKCU:\Software\Dolphin Emulator' -ErrorAction SilentlyContinue
        if ((Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) -or ($reg -and $reg.LocalUserConfig -and "$($reg.LocalUserConfig)" -ne '0')) { $user = Join-Path $dir 'User' }
        elseif ($reg -and $reg.UserConfigPath) { $user = $reg.UserConfigPath }
        elseif (Test-Path -LiteralPath (Join-Path $Docs 'Dolphin Emulator')) { $user = Join-Path $Docs 'Dolphin Emulator' }
        else { $user = Join-Path $env:APPDATA 'Dolphin Emulator' }
        $dirs += $user
    }
    foreach ($user in $dirs) {
        $cfg = Join-Path $user 'Config'
        if (-not (First-Time $cfg)) { continue }
        # GameCube controller 1
        $gcFile = Join-Path $cfg 'GCPadNew.ini'
        $gc = if (Test-Path -LiteralPath $gcFile) { Read-Ini $gcFile } else { New-Ini $gcFile }
        $dev = Get-Value $gc 'GCPad1' 'Device'
        if ($dev -and $dev -notmatch 'Keyboard' -and -not $Replace) { Note 'Dolphin (GameCube)' $gcFile 'Already set up' "Controller 1 already uses $dev`: left as it is." }
        else {
            $gcMap = [ordered]@{
                'Device' = 'XInput/0/Gamepad'
                'Buttons/A' = '`Button A`'; 'Buttons/B' = '`Button B`'; 'Buttons/X' = '`Button X`'; 'Buttons/Y' = '`Button Y`'
                'Buttons/Z' = '`Shoulder R`'; 'Buttons/Start' = 'Start'
                'Main Stick/Up' = '`Left Y+`'; 'Main Stick/Down' = '`Left Y-`'; 'Main Stick/Left' = '`Left X-`'; 'Main Stick/Right' = '`Left X+`'
                'Main Stick/Modifier' = '`Thumb L`'
                'C-Stick/Up' = '`Right Y+`'; 'C-Stick/Down' = '`Right Y-`'; 'C-Stick/Left' = '`Right X-`'; 'C-Stick/Right' = '`Right X+`'
                'Triggers/L' = '`Trigger L`'; 'Triggers/R' = '`Trigger R`'; 'Triggers/L-Analog' = '`Trigger L`'; 'Triggers/R-Analog' = '`Trigger R`'
                'D-Pad/Up' = '`Pad N`'; 'D-Pad/Down' = '`Pad S`'; 'D-Pad/Left' = '`Pad W`'; 'D-Pad/Right' = '`Pad E`'
                'Options/Always Connected' = 'True'
            }
            foreach ($k in $gcMap.Keys) { Set-Key $gc 'GCPad1' $k $gcMap[$k] }
            [void](Save-Ini $gc)
            Note 'Dolphin (GameCube)' $gcFile 'Set up' 'Controller 1: the Xbox controller.'
            # Port 1 must hold a standard controller (6); only an empty port (0) is changed.
            $coreFile = Join-Path $cfg 'Dolphin.ini'
            if (Test-Path -LiteralPath $coreFile) {
                $core = Read-Ini $coreFile
                if ((Get-Value $core 'Core' 'SIDevice0') -eq '0') { Set-Key $core 'Core' 'SIDevice0' '6'; [void](Save-Ini $core) }
            }
        }
        # Wii Remote 1, with a Nunchuk (a real Wii Remote connected to the PC is never touched)
        $wiiFile = Join-Path $cfg 'WiimoteNew.ini'
        $wii = if (Test-Path -LiteralPath $wiiFile) { Read-Ini $wiiFile } else { New-Ini $wiiFile }
        $dev = Get-Value $wii 'Wiimote1' 'Device'
        if ((Get-Value $wii 'Wiimote1' 'Source') -eq '2') { Note 'Dolphin (Wii)' $wiiFile 'Already set up' 'Wii Remote 1 is a real Wii Remote: left as it is.' }
        elseif ($dev -and $dev -notmatch 'Keyboard' -and -not $Replace) { Note 'Dolphin (Wii)' $wiiFile 'Already set up' "Wii Remote 1 already uses $dev`: left as it is." }
        else {
            $wiiMap = [ordered]@{
                'Device' = 'XInput/0/Gamepad'; 'Source' = '1'; 'Extension' = 'Nunchuk'
                'Buttons/A' = '`Button A`'; 'Buttons/B' = '`Trigger R`'; 'Buttons/1' = '`Button X`'; 'Buttons/2' = '`Button Y`'
                'Buttons/-' = 'Back'; 'Buttons/+' = 'Start'; 'Buttons/Home' = 'Guide'
                'D-Pad/Up' = '`Pad N`'; 'D-Pad/Down' = '`Pad S`'; 'D-Pad/Left' = '`Pad W`'; 'D-Pad/Right' = '`Pad E`'
                'IR/Up' = '`Right Y+`'; 'IR/Down' = '`Right Y-`'; 'IR/Left' = '`Right X-`'; 'IR/Right' = '`Right X+`'; 'IR/Recenter' = '`Thumb R`'
                'IR/Relative Input' = 'True'
                'Shake/X' = '`Shoulder R`'; 'Shake/Y' = '`Shoulder R`'; 'Shake/Z' = '`Shoulder R`'
                'Nunchuk/Buttons/C' = '`Shoulder L`'; 'Nunchuk/Buttons/Z' = '`Trigger L`'
                'Nunchuk/Stick/Up' = '`Left Y+`'; 'Nunchuk/Stick/Down' = '`Left Y-`'; 'Nunchuk/Stick/Left' = '`Left X-`'; 'Nunchuk/Stick/Right' = '`Left X+`'
                'Nunchuk/Shake/X' = '`Thumb L`'; 'Nunchuk/Shake/Y' = '`Thumb L`'; 'Nunchuk/Shake/Z' = '`Thumb L`'
            }
            foreach ($k in $wiiMap.Keys) { Set-Key $wii 'Wiimote1' $k $wiiMap[$k] }
            [void](Save-Ini $wii)
            Note 'Dolphin (Wii)' $wiiFile 'Set up' 'Wii Remote 1 + Nunchuk on the Xbox controller: RT = B, A = A, right stick points, LB/LT = C/Z.'
        }
    }
}

function Do-Cemu {
    foreach ($exe in (Exes 'Cemu')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'Cemu' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $cfg = if (Test-Path -LiteralPath (Join-Path $dir 'portable')) { Join-Path $dir 'portable' }
               elseif (Test-Path -LiteralPath (Join-Path $dir 'settings.xml')) { $dir }
               else { Join-Path $env:APPDATA 'Cemu' }
        $file = Join-Path $cfg 'controllerProfiles\controller0.xml'
        if (-not (First-Time $file)) { continue }
        $old = if (Test-Path -LiteralPath $file) { [IO.File]::ReadAllText($file) } else { $null }
        if ($old -and $old -match '<api>(XInput|SDLController|DirectInput|DSUController)</api>' -and -not $Replace) {
            Note 'Cemu' $file 'Already set up' 'Controller 1 already uses a controller: left as it is.'; continue
        }
        # Cemu's own Xbox layout for the Wii U GamePad (mapping id : XInput button), Nintendo-style positions.
        $pairs = @(@(1, 13), @(2, 12), @(3, 15), @(4, 14), @(5, 8), @(6, 9), @(7, 42), @(8, 43), @(9, 4), @(10, 5), @(11, 0), @(12, 1),
            @(13, 2), @(14, 3), @(15, 6), @(16, 7), @(17, 39), @(18, 45), @(19, 44), @(20, 38), @(21, 41), @(22, 47), @(23, 46), @(24, 40))
        $entries = ($pairs | ForEach-Object { "`t`t`t<entry>`r`n`t`t`t`t<mapping>$($_[0])</mapping>`r`n`t`t`t`t<button>$($_[1])</button>`r`n`t`t`t</entry>" }) -join "`r`n"
        $xml = "<?xml version=`"1.0`" encoding=`"UTF-8`"?>`r`n<emulated_controller>`r`n`t<type>Wii U GamePad</type>`r`n`t<toggle_display>0</toggle_display>`r`n" +
               "`t<controller>`r`n`t`t<api>XInput</api>`r`n`t`t<uuid>0</uuid>`r`n`t`t<display_name>Controller 1</display_name>`r`n`t`t<rumble>0</rumble>`r`n" +
               "`t`t<axis>`r`n`t`t`t<deadzone>0.15</deadzone>`r`n`t`t`t<range>1</range>`r`n`t`t</axis>`r`n" +
               "`t`t<rotation>`r`n`t`t`t<deadzone>0.15</deadzone>`r`n`t`t`t<range>1</range>`r`n`t`t</rotation>`r`n" +
               "`t`t<trigger>`r`n`t`t`t<deadzone>0.15</deadzone>`r`n`t`t`t<range>1</range>`r`n`t`t</trigger>`r`n" +
               "`t`t<mappings>`r`n$entries`r`n`t`t</mappings>`r`n`t</controller>`r`n</emulated_controller>`r`n"
        [void](Save-Text $file $xml $old)
        Note 'Cemu' $file 'Set up' 'Controller 1: a Wii U GamePad on the Xbox controller (Cemu replaces the keyboard here).'
    }
}

function Do-Melon {
    foreach ($exe in (Exes 'melonDS')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'melonDS' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $file = $null
        foreach ($c in @((Join-Path $dir 'portable\melonDS.toml'), (Join-Path $dir 'melonDS.toml'), (Join-Path $env:LOCALAPPDATA 'melonDS\melonDS.toml'),
                         (Join-Path $env:APPDATA 'melonDS\melonDS.toml'), (Join-Path $dir 'melonDS.ini'))) {
            if (Test-Path -LiteralPath $c) { $file = $c; break }
        }
        if (-not $file) { Note 'melonDS' $exe 'Skipped' 'Open melonDS once and close it, then run this again (it hasn''t made its settings yet).'; continue }
        if (-not (First-Time $file)) { continue }
        $ini = Read-Ini $file
        # One number per button: the SDL button, or a hat direction (0x100 | dir) joined with a stick axis.
        $map = [ordered]@{ 'A' = 0; 'B' = 1; 'X' = 2; 'Y' = 3; 'L' = 4; 'R' = 5; 'Select' = 6; 'Start' = 7
                           'Up' = 17891585; 'Down' = 16843012; 'Left' = 1114376; 'Right' = 65794 }
        $toml = $file -like '*.toml'
        $sec = if ($toml) { 'Instance0.Joystick' } else { 'Config' }
        $pre = if ($toml) { '' } else { 'Joy_' }
        $sep = if ($toml) { ' = ' } else { '=' }
        if (-not $toml -and -not (Find-Section $ini 'Config')) {
            # melonDS 0.9 keeps its settings without sections: the keys go at the end of the file
            $sec = $null
        }
        $bound = @(foreach ($k in $map.Keys) {
                if ($sec) { Get-Value $ini $sec "$pre$k" }
                else { $rx = Key-Rx "$pre$k"; foreach ($l in $ini.Lines) { if ($l -match $rx) { $Matches[1].Trim() } } }
            }) | Where-Object { $_ -and $_ -ne '-1' }
        $bound = @($bound)
        if ($bound.Count -and -not $Replace) { Note 'melonDS' $file 'Already set up' 'The DS buttons already have a controller: left as they are.'; continue }
        if ($sec) {
            foreach ($k in $map.Keys) { Set-Key $ini $sec "$pre$k" $map[$k] $sep }
            if ($toml) { if (-not (Get-Value $ini 'Instance0' 'JoystickID')) { Set-Key $ini 'Instance0' 'JoystickID' '0' $sep } }
        } else {
            foreach ($k in $map.Keys) {
                $rx = Key-Rx "$pre$k"
                $hit = -1
                for ($i = 0; $i -lt $ini.Lines.Count; $i++) { if ($ini.Lines[$i] -match $rx) { $hit = $i; break } }
                if ($hit -ge 0) { $ini.Lines[$hit] = "$pre$k=$($map[$k])" } else { $ini.Lines.Add("$pre$k=$($map[$k])") }
            }
            $jid = -1
            for ($i = 0; $i -lt $ini.Lines.Count; $i++) { if ($ini.Lines[$i] -match (Key-Rx 'JoystickID')) { $jid = $i; break } }
            if ($jid -lt 0) { $ini.Lines.Add('JoystickID=0') }
        }
        [void](Save-Ini $ini)
        Note 'melonDS' $file 'Set up' 'DS buttons on the Xbox controller (LB/RB = L/R, d-pad or left stick moves; keyboard kept).'
    }
}

function Do-mGBA {
    foreach ($exe in (Exes 'mGBA')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'mGBA' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $file = if (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) { Join-Path $dir 'config.ini' } else { Join-Path $env:APPDATA 'mGBA\config.ini' }
        if (-not (First-Time $file)) { continue }
        if (-not (Test-Path -LiteralPath $file)) { Note 'mGBA' $file 'Skipped' 'Open mGBA once and close it, then run this again (it hasn''t made its settings yet).'; continue }
        $ini = Read-Ini $file
        $a = Get-Value $ini 'gba.input.SDLB' 'keyA'
        if ($a -and $a -ne '-1' -and -not $Replace) { Note 'mGBA' $file 'Already set up' 'The GBA buttons already have a controller: left as they are.'; continue }
        $map = [ordered]@{ 'keyA' = '0'; 'keyB' = '1'; 'keySelect' = '6'; 'keyStart' = '7'; 'keyL' = '4'; 'keyR' = '5'
                           'hat0Up' = '6'; 'hat0Right' = '4'; 'hat0Down' = '7'; 'hat0Left' = '5'
                           'axisUpAxis' = '-1'; 'axisUpValue' = '-12288'; 'axisDownAxis' = '+1'; 'axisDownValue' = '12288'
                           'axisLeftAxis' = '-0'; 'axisLeftValue' = '-12288'; 'axisRightAxis' = '+0'; 'axisRightValue' = '12288' }
        # The pad's own profile (named after it, not a long id) is laid over the general one: it gets the same keys.
        $secs = @('gba.input.SDLB') + @(Section-Names $ini | Where-Object { $_ -like 'gba.input-profile.*' -and $_ -notmatch '^gba\.input-profile\.[0-9a-fA-F]{32}$' })
        foreach ($sec in $secs) {
            foreach ($k in $map.Keys) { Set-Key $ini $sec $k $map[$k] '=' }
            foreach ($k in @('axisLAxis', 'axisLValue', 'axisRAxis', 'axisRValue')) { Remove-Key $ini $sec $k }   # LB/RB are L/R instead
        }
        [void](Save-Ini $ini)
        Note 'mGBA' $file 'Set up' 'GBA buttons on the Xbox controller (LB/RB = L/R, d-pad or left stick moves; keyboard kept).'
    }
}

function Do-VBAM {
    $files = @()
    foreach ($exe in (Exes 'VBA-M')) {
        if (Is-Running $exe $null) { Note 'VBA-M' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $f = Join-Path (Split-Path -Parent $exe) 'vbam.ini'
        if (-not (Test-Path -LiteralPath $f)) { $f = Join-Path $env:APPDATA 'visualboyadvance-m\vbam.ini' }
        if (-not (Test-Path -LiteralPath $f)) { $f = Join-Path $env:LOCALAPPDATA 'visualboyadvance-m\vbam.ini' }
        $files += $f
    }
    foreach ($file in $files) {
        if (-not (First-Time $file)) { continue }
        if (-not (Test-Path -LiteralPath $file)) { Note 'VBA-M' $file 'Works already' 'An Xbox controller works with its own settings.'; continue }
        $ini = Read-Ini $file
        $defaults = [ordered]@{
            'Up' = 'Joy1-Button11,Joy1-Axis1-,Joy1-Hat0N'; 'Down' = 'Joy1-Button12,Joy1-Axis1+,Joy1-Hat0S'
            'Left' = 'Joy1-Button13,Joy1-Axis0-,Joy1-Hat0W'; 'Right' = 'Joy1-Button14,Joy1-Axis0+,Joy1-Hat0E'
            'A' = 'Joy1-Button1'; 'B' = 'Joy1-Button0'; 'L' = 'Joy1-Button9,Joy1-Axis4+'; 'R' = 'Joy1-Button10,Joy1-Axis5+'
            'Select' = 'Joy1-Button4'; 'Start' = 'Joy1-Button6'
        }
        $hasJoy = @(foreach ($k in $defaults.Keys) { Get-Value $ini 'Joypad/1' $k }) -match 'Joy\d'
        $mode = Get-Value $ini 'Joypad' 'SDLGameControllerMode'
        if ($hasJoy.Count -and $mode -ne '0') { Note 'VBA-M' $file 'Works already' 'An Xbox controller is set up.'; continue }
        if ($hasJoy.Count -and -not $Replace) { Note 'VBA-M' $file 'Already set up' 'It uses a controller in its older joystick mode: left as it is.'; continue }
        Set-Key $ini 'Joypad' 'SDLGameControllerMode' '1' '='
        foreach ($k in $defaults.Keys) {
            $keep = @((Get-Value $ini 'Joypad/1' $k) -split ',' | Where-Object { $_ -and $_ -notmatch '^Joy\d' })
            Set-Key $ini 'Joypad/1' $k ((@($keep) + ($defaults[$k] -split ',')) -join ',') '='
        }
        [void](Save-Ini $ini)
        Note 'VBA-M' $file 'Set up' 'The Xbox controller added (keyboard keys kept).'
    }
}

function Do-RetroArch {
    foreach ($exe in (Exes 'RetroArch')) {
        if (Is-Running $exe $null) { Note 'RetroArch' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $file = Join-Path (Split-Path -Parent $exe) 'retroarch.cfg'
        if (-not (Test-Path -LiteralPath $file)) { $file = Join-Path $env:APPDATA 'retroarch.cfg' }
        if (-not (First-Time $file)) { continue }
        if (-not (Test-Path -LiteralPath $file)) { Note 'RetroArch' $exe 'Works already' 'It finds an Xbox controller by itself.'; continue }
        $cfg = Read-Ini $file
        $hit = -1
        for ($i = 0; $i -lt $cfg.Lines.Count; $i++) { if ($cfg.Lines[$i] -match '^\s*input_autodetect_enable\s*=\s*"?false"?') { $hit = $i } }
        if ($hit -ge 0) {
            $cfg.Lines[$hit] = 'input_autodetect_enable = "true"'
            [void](Save-Ini $cfg)
            Note 'RetroArch' $file 'Set up' 'Controller auto-setup was switched off: switched back on (it finds an Xbox controller by itself).'
        } else {
            Note 'RetroArch' $file 'Works already' 'It finds an Xbox controller by itself.'
        }
    }
}

function Do-PPSSPP {
    foreach ($exe in (Exes 'PPSSPP')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'PPSSPP' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $mem = Join-Path $Docs 'PPSSPP'
        $inst = Join-Path $dir 'installed.txt'
        if (Test-Path -LiteralPath $inst) {
            $first = ((([IO.File]::ReadAllText($inst)).TrimStart([char]0xFEFF)) -split "`r?`n")[0].Trim()
            if ($first) { $mem = $first }
        } elseif (Test-Path -LiteralPath (Join-Path $dir 'memstick')) { $mem = Join-Path $dir 'memstick' }
        $file = Join-Path $mem 'PSP\SYSTEM\controls.ini'
        if (-not (First-Time $file)) { continue }
        if (-not (Test-Path -LiteralPath $file)) { Note 'PPSSPP' $exe 'Works already' 'An Xbox controller works with its own settings.'; continue }
        $ini = Read-Ini $file
        $all = @(foreach ($k in @('Cross', 'Circle', 'Up', 'Start')) { Get-Value $ini 'ControlMapping' $k })
        if (-not (Find-Section $ini 'ControlMapping') -or ($all -match '(^|,)20-').Count) { Note 'PPSSPP' $file 'Works already' 'An Xbox controller is set up.'; continue }
        # The mapping was saved before a controller was ever seen: the Xbox buttons are added to each line.
        $pad = [ordered]@{ 'Up' = '20-19'; 'Down' = '20-20'; 'Left' = '20-21'; 'Right' = '20-22'; 'Cross' = '20-96'; 'Circle' = '20-97'
                           'Square' = '20-99'; 'Triangle' = '20-100'; 'Start' = '20-108'; 'Select' = '20-109'; 'L' = '20-102'; 'R' = '20-103'
                           'An.Up' = '20-4002'; 'An.Down' = '20-4003'; 'An.Left' = '20-4001'; 'An.Right' = '20-4000' }
        foreach ($k in $pad.Keys) {
            $v = Get-Value $ini 'ControlMapping' $k
            Set-Key $ini 'ControlMapping' $k ($(if ($v) { "$v,$($pad[$k])" } else { $pad[$k] }))
        }
        [void](Save-Ini $ini)
        Note 'PPSSPP' $file 'Set up' 'The Xbox controller added to each button (keyboard keys kept).'
    }
}

function Do-Project64 {
    foreach ($exe in (Exes 'Project64')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'Project64' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $cfgFile = Join-Path $dir 'Config\Project64.cfg'
        if (-not (First-Time $cfgFile)) { continue }
        if (-not (Test-Path -LiteralPath $cfgFile)) { Note 'Project64' $exe 'Skipped' 'Open Project64 once and close it, then run this again (it hasn''t made its settings yet).'; continue }
        if (-not (Test-Path -LiteralPath (Join-Path $dir 'Plugin\Input\PJ64_NRage.dll'))) { Note 'Project64' $exe 'Skipped' 'Its N-Rage input plugin isn''t there (Plugin\Input\PJ64_NRage.dll): set the controller in Project64 itself.'; continue }
        $cfg = Read-Ini $cfgFile
        $nrFile = Join-Path $dir 'Config\NRage.ini'
        $nr = if (Test-Path -LiteralPath $nrFile) { Read-Ini $nrFile } else { New-Ini $nrFile }
        $isNRage = (Get-Value $cfg 'Plugin' 'Controller Dll') -eq 'Input\PJ64_NRage.dll'
        if ($isNRage -and (Get-Value $nr 'Controller 1' 'xInput') -eq '1' -and (Get-Value $nr 'Controller 1' 'Plugged') -eq '1' -and -not $Replace) {
            Note 'Project64' $cfgFile 'Already set up' 'Controller 1 is already an Xbox controller: left as it is.'; continue
        }
        # N-Rage in Xbox mode: no device id needed, and its own Xbox layout (A/B, LT = Z, RB = R, right stick = C buttons).
        Set-Key $cfg 'Plugin' 'Controller Dll' 'Input\PJ64_NRage.dll' '='
        [void](Save-Ini $cfg)
        Set-Key $nr 'Controller 1' 'Plugged' '1' '='
        Set-Key $nr 'Controller 1' 'xInput' '1' '='
        [void](Save-Ini $nr)
        $xcc = Join-Path $dir 'Config\XInput Controller 1 Config.xcc'
        if ($Replace -and (Test-Path -LiteralPath $xcc)) {
            Move-Item -LiteralPath $xcc -Destination "$xcc.before-xbox-$Stamp" -Force   # its default layout instead
            [void]$Changed.Add($xcc)
        }
        Note 'Project64' $cfgFile 'Set up' 'Controller 1: the Xbox controller, through its N-Rage plugin (A = A, B = B, LT = Z, RB = R, right stick = C buttons).'
    }
}

function Do-Azahar {
    foreach ($exe in (Exes 'Azahar')) {
        $dir = Split-Path -Parent $exe
        if (Is-Running $exe $null) { Note 'Azahar' $exe 'Skipped' 'It is open: close it and run this again.'; continue }
        $user = if (Test-Path -LiteralPath (Join-Path $dir 'user')) { Join-Path $dir 'user' } else { Join-Path $env:APPDATA 'Azahar' }
        $file = Join-Path $user 'config\qt-config.ini'
        if (-not (First-Time $file)) { continue }
        if (-not (Test-Path -LiteralPath $file)) { Note 'Azahar' $exe 'Skipped' 'Open Azahar once and close it, then run this again (it hasn''t made its settings yet).'; continue }
        $ini = Read-Ini $file
        $p = Get-Value $ini 'Controls' 'profile'
        $slot = if ($p -match '^\d+$') { [int]$p + 1 } else { 1 }
        $pre = "profiles\$slot\"
        if (-not (Get-Value $ini 'Controls' "$($pre)name") -and -not (Get-Value $ini 'Controls' "$($pre)button_a")) {
            Note 'Azahar' $file 'Skipped' 'Its controls haven''t been saved yet: open Azahar''s Controls settings once, press OK, then run this again.'; continue
        }
        $a = Get-Value $ini 'Controls' "$($pre)button_a"
        if ($a -match 'engine:sdl' -and -not $Replace) { Note 'Azahar' $file 'Already set up' 'The 3DS buttons already have a controller: left as they are.'; continue }
        $b = { param($n) "`"api:controller,button:$n,engine:sdl,maptype:all`"" }
        $map = [ordered]@{
            'button_a' = (& $b 1); 'button_b' = (& $b 0); 'button_x' = (& $b 3); 'button_y' = (& $b 2)
            'button_up' = (& $b 11); 'button_down' = (& $b 12); 'button_left' = (& $b 13); 'button_right' = (& $b 14)
            'button_l' = (& $b 9); 'button_r' = (& $b 10); 'button_start' = (& $b 6); 'button_select' = (& $b 4); 'button_home' = (& $b 5)
            'button_zl' = '"api:controller,axis:4,direction:+,threshold:0.5,engine:sdl,maptype:all"'
            'button_zr' = '"api:controller,axis:5,direction:+,threshold:0.5,engine:sdl,maptype:all"'
            'circle_pad' = '"api:controller,axis_x:0,axis_y:1,deadzone:0.1,engine:sdl,maptype:all"'
            'c_stick' = '"api:controller,axis_x:2,axis_y:3,deadzone:0.1,engine:sdl,maptype:all"'
        }
        foreach ($k in $map.Keys) {
            Set-Key $ini 'Controls' "$pre$k" $map[$k] '='
            Set-Key $ini 'Controls' "$pre$k\default" 'false' '='
        }
        [void](Save-Ini $ini)
        Note 'Azahar' $file 'Set up' '3DS buttons on the Xbox controller, Nintendo-style (Xbox B = 3DS A; Azahar replaces the keyboard here).'
    }
}

function Do-ReportOnly {
    foreach ($exe in (Exes 'Ryujinx')) {
        Note 'Ryujinx' $exe 'Do it in Ryujinx' 'Each controller has its own id there: in Ryujinx, Options > Settings > Input > Player 1, pick the Xbox controller once.'
    }
    foreach ($exe in (Exes 'Citra')) {
        Note 'Citra' $exe 'Do it in Citra' 'Emulation > Configure > Controls > Auto Map. (Azahar, Citra''s successor, is set up by this script.)'
    }
    foreach ($exe in (Exes 'Xenia')) {
        $dir = Split-Path -Parent $exe
        $root = if (Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) { $dir } else { Join-Path $Docs 'Xenia' }
        $file = @('xenia-canary.config.toml', 'xenia.config.toml') | ForEach-Object { Join-Path $root $_ } | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (-not $file -or -not (First-Time $file)) { if (-not $file) { Note 'Xenia' $exe 'Works already' 'It uses an Xbox controller as it is.' }; continue }
        $ini = Read-Ini $file
        $hid = Get-Value $ini 'HID' 'hid'
        if ($hid -match '"(nop|keyboard|winkey)"' -and -not (Is-Running $exe $null)) {
            Set-Key $ini 'HID' 'hid' '"any"'
            [void](Save-Ini $ini)
            Note 'Xenia' $file 'Set up' 'It was set to keyboard only: switched to controllers (any).'
        } else {
            Note 'Xenia' $file 'Works already' 'It uses an Xbox controller as it is.'
        }
    }
}

# ---------------------------------------------------------------- run

try {
    Write-Host ''
    Write-Host '  Retro Cloud: Xbox controller setup' -ForegroundColor Cyan
    Write-Host '  Gives every emulator on this PC an Xbox controller as player 1.'
    Write-Host '  Close your emulators first (an open one is skipped). Every file changed is backed up beside it.'
    Write-Host ''
    if ($Test) { $Replace = $env:RC_PAD_MODE -eq 'replace' }
    else {
        Write-Host '  If an emulator already has a controller set up:'
        Write-Host '     Enter = leave it as it is (recommended)'
        Write-Host '     R     = replace it with the Xbox layout'
        $Replace = (Read-Host '  Your choice') -match '^\s*r'
        Write-Host ''
    }
    Write-Host '  Looking for emulators (this takes a moment)...'
    $script:Found = Find-Emulators
    foreach ($step in @('Do-RetroArch', 'Do-VBAM', 'Do-mGBA', 'Do-Melon', 'Do-DuckStation', 'Do-PCSX2', 'Do-PPSSPP', 'Do-Project64',
                        'Do-Azahar', 'Do-Dolphin', 'Do-Cemu', 'Do-ReportOnly')) {
        try { & $step }
        catch { Note ($step -replace '^Do-', '') '' 'Problem' "Something went wrong, so it was left as it was: $($_.Exception.Message)" }
    }
    $missing = @('RetroArch', 'VBA-M', 'mGBA', 'melonDS', 'DuckStation', 'PCSX2', 'PPSSPP', 'Project64', 'Azahar', 'Dolphin', 'Cemu', 'Ryujinx', 'Xenia') |
               Where-Object { -not $script:Found.Contains($_) }

    Write-Host ''
    foreach ($r in $Results) {
        $colour = switch ($r.Result) { 'Set up' { 'Green' } 'Works already' { 'Green' } 'Already set up' { 'Gray' } 'Problem' { 'Red' } default { 'Yellow' } }
        Write-Host ('  {0,-20} {1,-16} {2}' -f $r.Emulator, $r.Result, $r.Detail) -ForegroundColor $colour
        if ($r.Where) { Write-Host ('  {0,-20} {1}' -f '', $r.Where) -ForegroundColor DarkGray }
    }
    if ($missing.Count) { Write-Host ''; Write-Host ('  Not found on this PC (skipped): ' + ($missing -join ', ')) -ForegroundColor DarkGray }
    Write-Host ''
    if ($Changed.Count) { Write-Host "  Done. $($Changed.Count) file(s) changed; each one's old copy is beside it, ending .before-xbox-$Stamp" -ForegroundColor Cyan }
    else { Write-Host '  Done. Nothing needed changing.' -ForegroundColor Cyan }
    Write-Host ''
    if ($Test) { $Results | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath $env:RC_PAD_REPORT -Encoding utf8 }
} catch {
    Write-Host "  Something went wrong: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
