@echo off
:: Signs every emulator on this PC in to RetroAchievements: sign in once (or use one already signed in) and they all get it (close them first)
setlocal
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
if not defined RC_RA_TEST pause
exit /b
##PS##
# Retro Cloud: sign in all my emulators. Each emulator keeps its own RetroAchievements login: after you type your password
# once, it keeps a login token instead. This finds the emulators on this PC (RetroArch, DuckStation, PCSX2, Dolphin,
# PPSSPP), takes the token from one that's already signed in (or, when none is, asks you to sign in once: your password
# goes only to RetroAchievements' own sign-in and is never saved, like EmuDeck) and puts it into the others, so you sign
# in once instead of five times. It never shows or saves the password or the token, backs up every file before changing it
# (<file>.before-ra-<date>), leaves an emulator alone while it's open (it would write its old settings back when it
# closes) and doesn't change anything else (hardcore mode stays as each emulator has it).
#
# Where and how each one keeps its login comes from its own source code (checked December 2026):
#   RetroArch   retroarch.cfg (beside it, else AppData\Roaming\RetroArch): cheevos_username, cheevos_token, cheevos_enable
#   DuckStation settings.ini [Cheevos] Username, Token, Enabled, LoginTimestamp; the token is AES-128-CBC encrypted with
#               SHA-256 (x101) of this PC's MachineGuid (not in portable mode) + the username (achievements.cpp)
#   PCSX2       inis\PCSX2.ini [Achievements] Username, Enabled, LoginTimestamp; the token in inis\secrets.ini (newer
#               builds; one in PCSX2.ini is moved there on start, older builds read it from PCSX2.ini)
#   Dolphin     Config\RetroAchievements.ini [Achievements] Username, ApiToken, Enabled
#   PPSSPP      PSP\SYSTEM\ppsspp.ini [Achievements] AchievementsUserName, AchievementsEnable; the token alone in
#               PSP\SYSTEM\ppsspp_retroachievements.dat
#
# The login can also come from Retro Cloud itself (the person signed in once in Your account): over SSH from the mini
# PC (RC_RA_JOB, a job file this reads and deletes at once; nothing is asked), or a one-time code from the dashboard
# (Your devices, this PC, Sign in its emulators) typed here instead of a password. Then the hardcore choice made in Your
# account is applied too, and which emulators got signed in goes back to the dashboard (the PC's card).
#
# For checking it on another machine: RC_RA_TEST=1 asks nothing (RC_RA_YES=1 says yes to the plan), RC_RA_ROOTS
# (;-separated) is where to look, RC_RA_DOCS / RC_RA_APPDATA stand in for Documents / AppData\Roaming, RC_RA_MACHINEGUID for
# this PC's MachineGuid, RC_RA_OUT is a file for the results (JSON, never with a token in it).
$ErrorActionPreference = 'Stop'
$Test = $env:RC_RA_TEST -eq '1'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Docs = if ($env:RC_RA_DOCS) { $env:RC_RA_DOCS } else { [Environment]::GetFolderPath('MyDocuments') }
$AppData = if ($env:RC_RA_APPDATA) { $env:RC_RA_APPDATA } else { $env:APPDATA }
$Utf8 = New-Object Text.UTF8Encoding($false)
$Results = New-Object System.Collections.ArrayList
$Hub = if ($env:RC_HUB) { $env:RC_HUB.TrimEnd('/') } else { '__RC_HUB_URL__' }   # this hub's address: filled in as the dashboard sends the script
$Hardcore = $null    # $true / $false from Retro Cloud: set it in every emulator; $null: leave each one as it is
$Code = $null
$Report = $null      # with a code: this PC's key for telling the dashboard later (the sign-in check)
$Auto = $false       # the hub asked (over SSH): no questions

# ---------------------------------------------------------------- settings files: read, back up, change one key, write
function Read-Lines($p) {   # a list it can add lines to (the comma keeps PowerShell from flattening it on return)
    $l = New-Object 'System.Collections.Generic.List[string]'
    if ($p -and (Test-Path -LiteralPath $p)) { $l.AddRange([string[]][IO.File]::ReadAllLines($p)) }
    return , $l
}
function Write-Lines($p, $lines) { [IO.File]::WriteAllText($p, (($lines -join "`r`n") + "`r`n"), $Utf8) }
function Backup($p) { if (Test-Path -LiteralPath $p) { Copy-Item -LiteralPath $p -Destination "$p.before-ra-$Stamp" -Force } }

function Ini-Get($lines, $section, $key) {
    $in = $section -eq ''
    foreach ($l in $lines) {
        $t = $l.Trim()
        if ($t -match '^\[(.+)\]$') { $in = $Matches[1] -ieq $section; continue }
        if ($in -and $t -match '^([^=;#]+?)\s*=\s*(.*)$' -and $Matches[1].Trim() -ieq $key) { return $Matches[2].Trim().Trim('"') }
    }
    return ''
}

function Ini-Set($lines, $section, $key, $value, $quote) {
    $v = if ($quote) { "`"$value`"" } else { $value }
    $line = "$key = $v"
    if ($section -eq '') {   # RetroArch: no sections
        for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match '^\s*([^=]+?)\s*=' -and $Matches[1] -ieq $key) { $lines[$i] = $line; return } }
        $lines.Add($line); return
    }
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -ieq "[$section]") { $start = $i; break } }
    if ($start -lt 0) { if ($lines.Count -and $lines[$lines.Count - 1].Trim()) { $lines.Add('') }; $lines.Add("[$section]"); $lines.Add($line); return }
    $end = $lines.Count
    for ($i = $start + 1; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -match '^\[.+\]$') { $end = $i; break } }
    for ($i = $start + 1; $i -lt $end; $i++) { if ($lines[$i] -match '^\s*([^=;#]+?)\s*=' -and $Matches[1].Trim() -ieq $key) { $lines[$i] = $line; return } }
    $at = $end
    while ($at -gt $start + 1 -and -not $lines[$at - 1].Trim()) { $at-- }
    $lines.Insert($at, $line)
}

# ---------------------------------------------------------------- DuckStation's token encryption (its achievements.cpp)
function Ds-Key($user, $portable) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $bytes = New-Object System.Collections.Generic.List[byte]
    if (-not $portable) {
        $guid = if ($env:RC_RA_MACHINEGUID) { $env:RC_RA_MACHINEGUID } else { (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Cryptography' -Name MachineGuid).MachineGuid }
        $bytes.AddRange([Text.Encoding]::ASCII.GetBytes($guid)); $bytes.Add(0)   # RegGetValueA's length counts the ending NUL
    }
    $bytes.AddRange([Text.Encoding]::UTF8.GetBytes($user))
    $key = $sha.ComputeHash($bytes.ToArray())
    for ($i = 0; $i -lt 100; $i++) { $key = $sha.ComputeHash($key) }
    return $key
}
function Ds-Aes($key) {
    $aes = [Security.Cryptography.Aes]::Create()
    $aes.Mode = 'CBC'; $aes.Padding = 'None'; $aes.KeySize = 128
    $aes.Key = [byte[]]$key[0..15]; $aes.IV = [byte[]]$key[16..31]
    return $aes
}
function Ds-Encrypt($token, $user, $portable) {
    $data = [Text.Encoding]::UTF8.GetBytes($token)
    $padded = New-Object byte[] ([Math]::Ceiling($data.Length / 16) * 16)
    [Array]::Copy($data, $padded, $data.Length)
    $enc = (Ds-Aes (Ds-Key $user $portable)).CreateEncryptor()
    return [Convert]::ToBase64String($enc.TransformFinalBlock($padded, 0, $padded.Length))
}
function Ds-Decrypt($b64, $user, $portable) {
    try { $data = [Convert]::FromBase64String($b64) } catch { return '' }
    if (-not $data.Length -or $data.Length % 16) { return '' }
    $plain = (Ds-Aes (Ds-Key $user $portable)).CreateDecryptor().TransformFinalBlock($data, 0, $data.Length)
    $n = [Array]::IndexOf($plain, [byte]0); if ($n -lt 0) { $n = $plain.Length }
    $t = [Text.Encoding]::UTF8.GetString($plain, 0, $n)
    if ($t -notmatch '^[A-Za-z0-9]{8,64}$') { return '' }   # not what a token looks like: this PC's key isn't the one it was made with
    return $t
}

# ---------------------------------------------------------------- each emulator: where its login is, read it, write it
function First-File($paths) { foreach ($p in $paths) { if ($p -and (Test-Path -LiteralPath $p)) { return $p } } return $null }

function Place($emu, $exe) {
    $dir = Split-Path $exe
    switch ($emu) {
        'RetroArch' { return @{ File = (First-File @((Join-Path $dir 'retroarch.cfg'), (Join-Path $AppData 'RetroArch\retroarch.cfg'))) } }
        'DuckStation' {
            $portable = (Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) -or (Test-Path -LiteralPath (Join-Path $dir 'settings.ini'))
            $f = if ($portable) { First-File @((Join-Path $dir 'settings.ini')) } else { First-File @((Join-Path $Docs 'DuckStation\settings.ini'), (Join-Path $env:LOCALAPPDATA 'DuckStation\settings.ini')) }
            return @{ File = $f; Portable = $portable }
        }
        'PCSX2' {
            $portable = (Test-Path -LiteralPath (Join-Path $dir 'portable.ini')) -or (Test-Path -LiteralPath (Join-Path $dir 'portable.txt'))
            $f = if ($portable) { First-File @((Join-Path $dir 'inis\PCSX2.ini')) } else { First-File @((Join-Path $Docs 'PCSX2\inis\PCSX2.ini')) }
            return @{ File = $f; Secrets = $(if ($f) { Join-Path (Split-Path $f) 'secrets.ini' }) }
        }
        'Dolphin' {
            $f = if (Test-Path -LiteralPath (Join-Path $dir 'portable.txt')) { Join-Path $dir 'User\Config\RetroAchievements.ini' } else { Join-Path $AppData 'Dolphin Emulator\Config\RetroAchievements.ini' }
            # Dolphin makes this file only once achievements are first opened: it can be made when its folder exists
            if (-not (Test-Path -LiteralPath $f) -and -not (Test-Path -LiteralPath (Split-Path $f))) { $f = $null }
            return @{ File = $f }
        }
        'PPSSPP' {
            $f = First-File @((Join-Path $dir 'memstick\PSP\SYSTEM\ppsspp.ini'), (Join-Path $Docs 'PPSSPP\PSP\SYSTEM\ppsspp.ini'))
            return @{ File = $f; Secret = $(if ($f) { Join-Path (Split-Path $f) 'ppsspp_retroachievements.dat' }) }
        }
    }
}

function Read-Login($emu, $pl) {   # @{ User; Token } or $null
    if (-not $pl.File) { return $null }
    $l = Read-Lines $pl.File
    switch ($emu) {
        'RetroArch' { $u = Ini-Get $l '' 'cheevos_username'; $t = Ini-Get $l '' 'cheevos_token' }
        'DuckStation' { $u = Ini-Get $l 'Cheevos' 'Username'; $e = Ini-Get $l 'Cheevos' 'Token'; $t = if ($u -and $e) { Ds-Decrypt $e $u $pl.Portable } else { '' } }
        'PCSX2' { $u = Ini-Get $l 'Achievements' 'Username'; $t = Ini-Get (Read-Lines $pl.Secrets) 'Achievements' 'Token'; if (-not $t) { $t = Ini-Get $l 'Achievements' 'Token' } }
        'Dolphin' { $u = Ini-Get $l 'Achievements' 'Username'; $t = Ini-Get $l 'Achievements' 'ApiToken' }
        'PPSSPP' { $u = Ini-Get $l 'Achievements' 'AchievementsUserName'; $t = if ($pl.Secret -and (Test-Path -LiteralPath $pl.Secret)) { ([IO.File]::ReadAllText($pl.Secret)).Trim() } else { '' } }
    }
    if ($u -and $t) { return @{ User = $u; Token = $t } }
    return $null
}

function Write-Login($emu, $pl, $user, $token) {   # backs up every file it changes first
    $now = [string][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $f = $pl.File
    if ($emu -eq 'Dolphin' -and -not (Test-Path -LiteralPath $f)) { Write-Lines $f (Read-Lines $null) }
    Backup $f
    $l = Read-Lines $f
    switch ($emu) {
        'RetroArch' { Ini-Set $l '' 'cheevos_enable' 'true' $true; Ini-Set $l '' 'cheevos_username' $user $true; Ini-Set $l '' 'cheevos_token' $token $true; Ini-Set $l '' 'cheevos_password' '' $true }
        'DuckStation' { Ini-Set $l 'Cheevos' 'Enabled' 'true'; Ini-Set $l 'Cheevos' 'Username' $user; Ini-Set $l 'Cheevos' 'Token' (Ds-Encrypt $token $user $pl.Portable); Ini-Set $l 'Cheevos' 'LoginTimestamp' $now }
        'PCSX2' {
            Ini-Set $l 'Achievements' 'Enabled' 'true'; Ini-Set $l 'Achievements' 'Username' $user; Ini-Set $l 'Achievements' 'LoginTimestamp' $now
            Ini-Set $l 'Achievements' 'Token' $token   # older builds read it here; newer ones move it into secrets.ini on start
            Backup $pl.Secrets
            $s = Read-Lines $pl.Secrets; Ini-Set $s 'Achievements' 'Token' $token; Write-Lines $pl.Secrets $s
        }
        'Dolphin' { Ini-Set $l 'Achievements' 'Enabled' 'True'; Ini-Set $l 'Achievements' 'Username' $user; Ini-Set $l 'Achievements' 'ApiToken' $token }
        'PPSSPP' { Ini-Set $l 'Achievements' 'AchievementsEnable' 'True'; Ini-Set $l 'Achievements' 'AchievementsUserName' $user; Backup $pl.Secret; [IO.File]::WriteAllText($pl.Secret, $token, $Utf8) }
    }
    if ($null -ne $Hardcore) { Set-Hardcore $emu $l $Hardcore }
    Write-Lines $f $l
}

$HardcoreKey = @{ RetroArch = @('', 'cheevos_hardcore_mode_enable'); DuckStation = @('Cheevos', 'ChallengeMode'); PCSX2 = @('Achievements', 'ChallengeMode')
    Dolphin = @('Achievements', 'HardcoreEnabled'); PPSSPP = @('Achievements', 'AchievementsChallengeMode') }
function Set-Hardcore($emu, $l, $on) {
    $k = $HardcoreKey[$emu]
    $v = if ($emu -in @('Dolphin', 'PPSSPP')) { if ($on) { 'True' } else { 'False' } } else { if ($on) { 'true' } else { 'false' } }
    Ini-Set $l $k[0] $k[1] $v ($emu -eq 'RetroArch')
}
function Get-Hardcore($emu, $pl) {
    if (-not $pl.File) { return $null }
    $k = $HardcoreKey[$emu]
    return @('true', '1', 'yes', 'on') -contains (Ini-Get (Read-Lines $pl.File) $k[0] $k[1]).ToLowerInvariant()
}

# ---------------------------------------------------------------- the login from Retro Cloud (SSH job, or a one-time code)
function Hub-Login {
    if ($env:RC_RA_JOB -and (Test-Path -LiteralPath $env:RC_RA_JOB)) {
        $j = Get-Content -Raw -LiteralPath $env:RC_RA_JOB | ConvertFrom-Json
        Remove-Item -LiteralPath $env:RC_RA_JOB -Force   # the login is read: it doesn't stay on the disk
        $script:Auto = $true
        return @($j.user, $j.token, $j.hardcore)
    }
    $c = if ($Test) { $env:RC_RA_CODE } else { Read-Host "Have a code from the dashboard (your PC's card, Sign in its emulators)? Type it, or press Enter to skip" }
    if (-not $c) { return $null }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    try { $r = Invoke-RestMethod -Uri ("$Hub/api/ra/code-login?code=" + [Uri]::EscapeDataString($c)) -TimeoutSec 20 }
    catch {
        $m = try { ($_.ErrorDetails.Message | ConvertFrom-Json).error } catch { $null }
        Write-Host ("That code didn't work: " + $(if ($m) { $m } else { "couldn't reach Retro Cloud" }))
        return $null
    }
    if (-not $r.token) { Write-Host "Retro Cloud has no emulator login for you yet: sign in once in Your account first."; return $null }
    $script:Code = $c
    if ($r.report) { $script:Report = @{ hub = $Hub; device = $r.device; key = $r.report } }
    return @($r.user, $r.token, $r.hardcore)
}

# ---------------------------------------------------------------- finding the emulators (as the sign-in check does)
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
    $found = New-Object System.Collections.ArrayList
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
                foreach ($pat in $ExeNames.Keys) { if ($f.Name -like $pat) { [void]$found.Add(@{ Emu = $ExeNames[$pat]; Exe = $f.FullName }); break } }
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
    return , $found
}

function Is-Running($exe) {
    if ($Test) { return $env:RC_RA_RUNNING -and ($exe -like "*$($env:RC_RA_RUNNING)*") }
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) { try { if ($p.Path -and ($p.Path -ieq $exe)) { return $true } } catch { } }
    return $false
}

function Get-Login {   # @(user, token) from RetroAchievements' own sign-in (login2), as emulators do; $null if not
    if ($Test) { $u = $env:RC_RA_TEST_USER; $p = $env:RC_RA_TEST_PASS }
    else {
        $u = Read-Host "Your RetroAchievements username (Enter to stop)"
        if (-not $u) { return $null }
        $sec = Read-Host "Your RetroAchievements password (hidden)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
        try { $p = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    }
    if (-not $u -or -not $p) { return $null }
    $url = if ($env:RC_RA_CONNECT) { $env:RC_RA_CONNECT } else { 'https://retroachievements.org/dorequest.php' }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $r = $null
    try { $r = Invoke-RestMethod -Uri $url -Method Post -Body @{ r = 'login2'; u = $u; p = $p } -UserAgent 'RetroCloud-Toolbox/1.0' -TimeoutSec 20 }
    catch { try { $r = $_.ErrorDetails.Message | ConvertFrom-Json } catch { $r = $null } }
    finally { $p = $null }
    if ($r -and $r.Success -and $r.Token) { return @($(if ($r.User) { $r.User } else { $u }), $r.Token) }
    Write-Host ("RetroAchievements didn't accept that: " + $(if ($r -and $r.Error) { $r.Error } else { "couldn't reach it (check the internet connection)" }))
    return $null
}

function Note($emu, $exe, $result, $detail) { [void]$Results.Add([pscustomobject]@{ Emulator = $emu; Exe = $exe; Result = $result; Detail = $detail }) }
function Save-Results {
    if ($env:RC_RA_OUT) { ConvertTo-Json -InputObject @($Results) -Depth 3 | Set-Content -LiteralPath $env:RC_RA_OUT -Encoding UTF8 }
    if ($Code) {   # which emulators are signed in, for this PC's card on the dashboard (never the login)
        $rows = @($Results | ForEach-Object { @{ name = $_.Emulator; state = $_.Result; user = $_.Detail } })
        try { Invoke-RestMethod -Uri "$Hub/api/ra/code-status" -Method Post -ContentType 'application/json' -Headers @{ 'X-RetroCloud' = '1' } -Body (ConvertTo-Json @{ code = $Code; emulators = $rows } -Depth 4) -TimeoutSec 20 | Out-Null }
        catch { Write-Host "(Couldn't tell the dashboard; it shows this PC's emulators next time.)" }
    }
    if ($Report) { Keep-CardUpToDate }
}

# The key for the sign-in check, and (if you want) that check quietly each time you sign in to Windows
function Keep-CardUpToDate {
    $dir = Join-Path $env:LOCALAPPDATA 'RetroCloud'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    ConvertTo-Json $Report | Set-Content -LiteralPath (Join-Path $dir 'ra-report.json') -Encoding UTF8
    $ask = "Keep this PC's card on the dashboard up to date: check its emulators quietly each time you sign in to Windows? (y/n)"
    $yes = if ($Test) { $env:RC_RA_TASK -eq '1' } else { (Read-Host $ask) -match '^(y|yes)$' }
    if (-not $yes) { "OK: run the RetroAchievements sign-in check from the Toolbox now and then to update it."; return }
    $chk = Join-Path $dir 'RetroAchievements sign-in check.bat'
    try { Invoke-WebRequest -Uri "$Hub/api/ra/check-script" -OutFile $chk -UseBasicParsing -TimeoutSec 20 }
    catch { "Couldn't get the check from Retro Cloud just now: nothing added."; return }
    $q = $chk.Replace("'", "''")
    $cmd = "`$env:RC_RA_TEST = '1'; `$s = [IO.File]::ReadAllText('$q'); `$i = `$s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression `$s.Substring(`$i) | Out-Null"
    if ($Test) { "Would add the sign-in task: $cmd"; return }
    $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "' + $cmd + '"')
    $t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
    Register-ScheduledTask -TaskName 'Retro Cloud RetroAchievements check' -Action $a -Trigger $t -Principal $p -Force | Out-Null
    "Added: each time you sign in to Windows, this PC's emulators are checked (reads only) and its card updated."
    "(To stop it: Task Scheduler, 'Retro Cloud RetroAchievements check', Delete.)"
}

# ---------------------------------------------------------------- the plan, then (once you say yes) the changes
"Looking for emulators on this PC..."
$emus = Find-Emulators
if (-not $emus.Count) { "No RetroArch, DuckStation, PCSX2, Dolphin or PPSSPP found on this PC."; Save-Results; return }
foreach ($e in $emus) {
    $e.Place = Place $e.Emu $e.Exe; $e.Login = Read-Login $e.Emu $e.Place
    $twins = @($emus | Where-Object { $_.Emu -eq $e.Emu }).Count -gt 1   # two copies of one emulator: say which folder
    $e.Name = if ($twins) { "$($e.Emu) (" + (Split-Path (Split-Path $e.Exe) -Leaf) + ")" } else { $e.Emu }
}

$logins = @($emus | Where-Object { $_.Login })
$fromHub = Hub-Login
if ($fromHub) {
    $user, $token, $fromName, $Hardcore = $fromHub[0], $fromHub[1], 'Retro Cloud', $fromHub[2]
} elseif (-not $logins.Count) {
    ""
    "None of them is signed in to RetroAchievements yet. Sign in once here and every emulator gets it, like EmuDeck."
    "Your password goes to RetroAchievements only, once, and is never saved: only the login it gives back is written into the emulators."
    $got = Get-Login
    if (-not $got) {
        "Nothing changed. (Or sign in once in any emulator, close it, and run this again: it copies that login to the rest.)"
        foreach ($e in $emus) { Note $e.Emu $e.Exe 'nothing to copy' '' }
        Save-Results; return
    }
    $user, $token, $fromName = $got[0], $got[1], 'RetroAchievements'
} else {
$users = @($logins | ForEach-Object { $_.Login.User } | Select-Object -Unique)
$user = $users[0]
if ($users.Count -gt 1) {
    ""
    "Your emulators are signed in to different RetroAchievements accounts: " + ($users -join ', ')
    if ($Test) { $user = if ($env:RC_RA_USER) { $env:RC_RA_USER } else { $users[0] } }
    else {
        for ($i = 0; $i -lt $users.Count; $i++) { "  $($i + 1)) $($users[$i])" }
        $pick = Read-Host "Which one should every emulator use? (1-$($users.Count))"
        if ($pick -notmatch '^\d+$' -or [int]$pick -lt 1 -or [int]$pick -gt $users.Count) { "Nothing changed."; Save-Results; return }
        $user = $users[[int]$pick - 1]
    }
}
$from = $logins | Where-Object { $_.Login.User -eq $user } | Select-Object -First 1
$token, $fromName = $from.Login.Token, $from.Name
}

""
"Signed in as $user in ${fromName}: that login goes to " + $(if ($fromName -in @('RetroAchievements', 'Retro Cloud')) { "every emulator." } else { "the others." })
if ($null -ne $Hardcore) { "Hardcore mode: " + $(if ($Hardcore) { "on" } else { "off" }) + " in every emulator (as chosen in Your account)." }
$todo = @()
foreach ($e in $emus) {
    $same = $e.Login -and $e.Login.User -eq $user -and $e.Login.Token -eq $token
    if ($same -and ($null -eq $Hardcore -or (Get-Hardcore $e.Emu $e.Place) -eq $Hardcore)) { "  OK   $($e.Name): already signed in as $user"; Note $e.Emu $e.Exe 'already signed in' $user; continue }
    if (-not $e.Place.File) { "  --   $($e.Name): hasn't been opened yet. Open it once, close it, and run this again."; Note $e.Emu $e.Exe 'not opened yet' ''; continue }
    if (Is-Running $e.Exe) { "  --   $($e.Name): it's open. Close it and run this again (it would put its old login back when it closes)."; Note $e.Emu $e.Exe 'open' ''; continue }
    "  ->   $($e.Name): " + $(if ($same) { "hardcore will be " + $(if ($Hardcore) { "on" } else { "off" }) } elseif ($e.Login) { "signed in as $($e.Login.User), will be $user" } else { "will be signed in as $user" })
    $todo += $e
}
if (-not $todo.Count) { ""; "Nothing to do: every emulator that can be is signed in."; Save-Results; return }
""
$yes = if ($Auto) { $true } elseif ($Test) { $env:RC_RA_YES -eq '1' } else { (Read-Host "Sign them in? Every file is backed up first (y/n)") -match '^(y|yes)$' }
if (-not $yes) { "Nothing changed."; foreach ($e in $todo) { Note $e.Emu $e.Exe 'not done' '' }; Save-Results; return }
foreach ($e in $todo) {
    try { Write-Login $e.Emu $e.Place $user $token; "  OK   $($e.Name): signed in as $user"; Note $e.Emu $e.Exe 'signed in' $user }
    catch { "  !!   $($e.Name): couldn't change its settings ($($_.Exception.Message)). Its files were backed up first (.before-ra-$Stamp)."; Note $e.Emu $e.Exe 'failed' $_.Exception.Message }
}
""
"Done. Open each emulator once: it signs in by itself (and says so). If one says the login failed, sign in there by hand."
Save-Results
