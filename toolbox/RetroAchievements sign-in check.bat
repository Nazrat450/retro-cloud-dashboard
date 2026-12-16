@echo off
:: Checks which emulators on this PC are signed in to RetroAchievements, and how to sign in the rest (changes nothing)
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_RA_TEST pause
exit /b
##PS##
# Retro Cloud: RetroAchievements sign-in check. Achievements only unlock in an emulator that is itself signed in to
# RetroAchievements (each one has its own login), so this finds the emulators on this PC, reads each one's own settings
# file and says: signed in as who, whether achievements and hardcore mode are on, or how to sign in. It only reads: it
# never changes a setting, never shows a login token and never asks for a password (you type that into the emulator).
#
# Settings places come from each emulator's own source (checked December 2026). For checking it on another machine:
# RC_RA_TEST=1 asks nothing, RC_RA_ROOTS (;-separated) is where to look for emulators, RC_RA_DOCS and RC_RA_APPDATA stand
# in for Documents and AppData\Roaming, RC_RA_OUT is a file to write the results to (JSON).
#
# A PC signed in with a code from the dashboard keeps a key in %LOCALAPPDATA%\RetroCloud\ra-report.json: with it, this
# tells the dashboard which emulators are signed in (for the PC's card; never a login), each time it runs.
$ErrorActionPreference = 'Stop'
$Docs = if ($env:RC_RA_DOCS) { $env:RC_RA_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$AppData = if ($env:RC_RA_APPDATA) { $env:RC_RA_APPDATA } else { $env:APPDATA }
$Results = New-Object System.Collections.ArrayList

# ---------------------------------------------------------------- reading settings files (never writing them)
function Read-Ini($path) {
    $out = @{}
    $sec = ''
    foreach ($line in [IO.File]::ReadAllLines($path)) {
        $t = $line.Trim()
        if ($t -match '^\[(.+)\]$') { $sec = $Matches[1].ToLowerInvariant(); continue }
        if ($t -match '^([^=;#]+?)\s*=\s*(.*)$') { $out["$sec/" + $Matches[1].Trim().ToLowerInvariant()] = $Matches[2].Trim().Trim('"') }
    }
    return $out
}

function Is-On($v) { return @('true', '1', 'yes', 'on') -contains ([string]$v).ToLowerInvariant() }

function Note($emu, $file, $user, $enabled, $hardcore, $how, $was) {
    $state = if (-not $file) { 'no settings yet' } elseif ($user -and $enabled) { 'signed in' } elseif ($user) { 'signed in, achievements off' } elseif ($was) { 'signed out' } else { 'not signed in' }
    [void]$Results.Add([pscustomobject]@{ Emulator = $emu; State = $state; User = $(if ($user) { $user } else { $was }); Hardcore = [bool]$hardcore; Settings = $file; How = $how })
}

# ---------------------------------------------------------------- where each emulator keeps its settings
function First-File($paths) { foreach ($p in $paths) { if ($p -and (Test-Path -LiteralPath $p)) { return $p } } return $null }

function Check-RetroArch($exe) {
    $dir = Split-Path $exe
    $f = First-File @((Join-Path $dir 'retroarch.cfg'), (Join-Path $AppData 'RetroArch\retroarch.cfg'))
    $how = 'Open RetroArch: Settings, Achievements. Turn Achievements on, type your RetroAchievements username and password there.'
    if (-not $f) { return Note 'RetroArch' $null $null $false $false $how }
    $c = Read-Ini $f
    $user = if ($c['/cheevos_token']) { $c['/cheevos_username'] } else { $null }   # the token is there once a login worked (not shown)
    Note 'RetroArch' $f $user (Is-On $c['/cheevos_enable']) (Is-On $c['/cheevos_hardcore_mode_enable']) $how $c['/cheevos_username']
}

function Check-DuckStation($exe) {
    $dir = Split-Path $exe
    $portable = (Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) -or (Test-Path -LiteralPath (Join-Path $dir 'settings.ini'))
    $f = if ($portable) { First-File @((Join-Path $dir 'settings.ini')) } else { First-File @((Join-Path $Docs 'DuckStation\settings.ini'), (Join-Path $env:LOCALAPPDATA 'DuckStation\settings.ini')) }
    $how = 'Open DuckStation: Settings, Achievements. Tick Enable Achievements, then Login and type your RetroAchievements username and password.'
    if (-not $f) { return Note 'DuckStation' $null $null $false $false $how }
    $c = Read-Ini $f
    $user = if ($c['cheevos/token']) { $c['cheevos/username'] } else { $null }
    Note 'DuckStation' $f $user (Is-On $c['cheevos/enabled']) (Is-On $c['cheevos/challengemode']) $how $c['cheevos/username']
}

function Check-PCSX2($exe) {
    $dir = Split-Path $exe
    $portable = (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) -or (Test-Path -LiteralPath (Join-Path $dir 'portable.txt'))
    $f = if ($portable) { First-File @((Join-Path $dir 'inis\PCSX2.ini')) } else { First-File @((Join-Path $Docs 'PCSX2\inis\PCSX2.ini')) }
    $how = 'Open PCSX2: Settings, Achievements. Tick Enable Achievements, then Login and type your RetroAchievements username and password.'
    if (-not $f) { return Note 'PCSX2' $null $null $false $false $how }
    $c = Read-Ini $f
    $sec = Join-Path (Split-Path $f) 'secrets.ini'   # newer builds keep the token here
    $tok = $c['achievements/token']; if (-not $tok -and (Test-Path -LiteralPath $sec)) { $tok = (Read-Ini $sec)['achievements/token'] }
    $user = if ($tok) { $c['achievements/username'] } else { $null }
    Note 'PCSX2' $f $user (Is-On $c['achievements/enabled']) (Is-On $c['achievements/challengemode']) $how $c['achievements/username']
}

function Check-Dolphin($exe) {
    $dir = Split-Path $exe
    $portable = Test-Path -LiteralPath (Join-Path $dir 'portable.txt')
    $f = if ($portable) { First-File @((Join-Path $dir 'User\Config\RetroAchievements.ini')) } else { First-File @((Join-Path $AppData 'Dolphin Emulator\Config\RetroAchievements.ini')) }
    $how = 'Open Dolphin: Tools, Achievements. Tick Enable, type your RetroAchievements username and password and press Log In.'
    if (-not $f) { return Note 'Dolphin' $null $null $false $false $how }
    $c = Read-Ini $f
    $user = if ($c['achievements/apitoken']) { $c['achievements/username'] } else { $null }
    Note 'Dolphin' $f $user (Is-On $c['achievements/enabled']) (Is-On $c['achievements/hardcoreenabled']) $how $c['achievements/username']
}

function Check-PPSSPP($exe) {
    $dir = Split-Path $exe
    $f = First-File @((Join-Path $dir 'memstick\PSP\SYSTEM\ppsspp.ini'), (Join-Path $Docs 'PPSSPP\PSP\SYSTEM\ppsspp.ini'))
    $how = 'Open PPSSPP: Settings, Tools, Achievements. Turn them on and log in with your RetroAchievements username and password.'
    if (-not $f) { return Note 'PPSSPP' $null $null $false $false $how }
    $c = Read-Ini $f
    Note 'PPSSPP' $f ($c['achievements/achievementsusername']) (Is-On $c['achievements/achievementsenable']) (Is-On $c['achievements/achievementschallengemode']) $how
}

# ---------------------------------------------------------------- finding the emulators
$ExeNames = [ordered]@{
    'retroarch.exe' = 'RetroArch'; 'duckstation-qt-x64-ReleaseLTCG.exe' = 'DuckStation'; 'duckstation*.exe' = 'DuckStation'
    'pcsx2-qt.exe' = 'PCSX2'; 'pcsx2*.exe' = 'PCSX2'; 'Dolphin.exe' = 'Dolphin'; 'PPSSPPWindows64.exe' = 'PPSSPP'; 'PPSSPPWindows.exe' = 'PPSSPP'
}
$SkipDirs = @('windows', '$recycle.bin', 'system volume information', 'programdata', 'appdata', 'node_modules', '.git',
    'windowsapps', 'winsxs', 'recovery', 'perflogs', 'msocache', 'windows kits', 'microsoft', 'common files', 'temp',
    'shadercache', 'drivers', 'intel', 'nvidia', 'amd', 'windows defender', 'windows nt', 'internet explorer')

function Search-Roots {
    if ($env:RC_RA_ROOTS) { return @($env:RC_RA_ROOTS -split ';' | Where-Object { $_ } | ForEach-Object { @{ Path = $_; Depth = 5 } }) }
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
                        break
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

# ---------------------------------------------------------------- the check
"Looking for emulators on this PC (it only reads their settings)..."
$Found = Find-Emulators
foreach ($emu in $Found.Keys) {
    foreach ($exe in $Found[$emu]) {
        try { & ("Check-" + $emu) $exe } catch { [void]$Results.Add([pscustomobject]@{ Emulator = $emu; State = "couldn't read its settings"; User = $null; Hardcore = $false; Settings = $exe; How = "$_" }) }
    }
}
""
if (-not $Results.Count) {
    "No RetroArch, DuckStation, PCSX2, Dolphin or PPSSPP found on this PC."
} else {
    foreach ($r in $Results) {
        $line = switch ($r.State) {
            'signed in' { "OK   $($r.Emulator): signed in as $($r.User)" + $(if ($r.Hardcore) { ' (hardcore on)' } else { ' (hardcore off: achievements count as softcore)' }) }
            'signed in, achievements off' { "--   $($r.Emulator): signed in as $($r.User), but achievements are switched off. $($r.How)" }
            'signed out' { "--   $($r.Emulator): signed out (it remembers $($r.User), but its login has ended). Log in again: $($r.How)" }
            'no settings yet' { "--   $($r.Emulator): hasn't been opened yet, so it isn't signed in. $($r.How)" }
            default { "--   $($r.Emulator): not signed in. $($r.How)" }
        }
        $line
    }
    ""
    "Your RetroAchievements username is the one you linked in Retro Cloud (Your account). Sign in with the same one in every emulator."
}
if ($env:RC_RA_OUT) { ConvertTo-Json -InputObject @($Results) -Depth 3 | Set-Content -LiteralPath $env:RC_RA_OUT -Encoding UTF8 }
$rep = Join-Path $env:LOCALAPPDATA 'RetroCloud\ra-report.json'
if (Test-Path -LiteralPath $rep) {   # this PC's card on the dashboard
    try {
        $k = Get-Content -Raw -LiteralPath $rep | ConvertFrom-Json
        $rows = @($Results | ForEach-Object { @{ name = $_.Emulator; state = $_.State; user = $_.User } })
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-RestMethod -Uri ($k.hub.TrimEnd('/') + '/api/ra/check-status') -Method Post -ContentType 'application/json' -Headers @{ 'X-RetroCloud' = '1' } `
            -Body (ConvertTo-Json @{ device = $k.device; key = $k.key; emulators = $rows } -Depth 4) -TimeoutSec 20 | Out-Null
        "(This PC's card on the dashboard is up to date.)"
    } catch { "(Couldn't tell the dashboard this time.)" }
}
