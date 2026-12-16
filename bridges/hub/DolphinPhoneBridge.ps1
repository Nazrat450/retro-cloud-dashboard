# Retro Cloud - Dolphin (Android) save bridge. Runs on the hub, in the auto-logged-in session
# (the only one with NAS credentials), started by the "RetroCloud Dolphin Phone Bridge" scheduled task.
#
# The standalone Dolphin app keeps GameCube saves in Android/data/org.dolphinemu.dolphinemu/files/GC,
# which Android 11+ hides from every app (Syncthing included) - only ADB can reach it. So this loop
# connects to the phone over Wi-Fi ADB and keeps that folder two-way in step with the hub's
# "GameCube (Dolphin)" Syncthing folder on the hub, which Syncthing then shares with the PC.
#
# Rules: contents decide first - when the two copies differ, whichever one changed since they last
# matched (per-file baseline hash in the state file) is copied over the other. Only when both changed,
# or there's no baseline yet, does the newest timestamp win; on the very first run the hub (PC) copy
# wins any clash, because the PC is the source of truth. Deletions are never mirrored. Nothing on the phone is overwritten while
# a Dolphin game is open there. Any file about to be replaced is first copied into the folder's
# .stversions so Syncthing's own versioning cleanup manages it. SRAM.raw is per-device console
# settings, not a save, so it is left alone.

$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$Root      = Get-RcHubDir
$Adb       = "$Root\platform-tools\adb.exe"
$PhoneDir  = '/storage/emulated/0/Android/data/org.dolphinemu.dolphinemu/files/GC'
$HubDir    = Get-RcSaveDir 'gc'
$Phone     = Get-RcAdbPhone   # the admin's phone, as the setup wizard named it
$PhoneId   = $Phone.Syncthing
$PhoneSerial = $Phone.Serial   # that phone's own serial: any other phone ADB can reach is never bridged
$FolderId  = 'gc-dolphin'
$State     = "$Root\dolphin-bridge.state.json"
$Log       = "$Root\dolphin-bridge.log"
$Skip      = '^(SRAM.*\.raw)$|(^|/)\.st|\.tmp$|^\.syncthing|\.bridge-tmp$|\.sync-conflict-'   # a conflict copy waits on the hub for a choice, never goes to the phone
$Tolerance = 2   # seconds; FUSE/SMB timestamp rounding
$AzaharSdmc = '/storage/emulated/0/Azahar/sdmc'
$AzaharHub  = Get-RcSaveDir '3ds'
$NasHash    = @{}   # NAS file hash cache keyed by path|mtime|size, so the hub copy is only re-read when it changes
$DashboardUrl = Get-RcDashboardUrl

function Write-Log($m) {
    Add-Content $Log ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $m)
    if ((Get-Item $Log).Length -gt 1MB) { Move-Item $Log "$Log.old" -Force }
}
# read once: opening config.xml on every call can stop Syncthing saving it (Windows "Access is denied")
$script:StKey = $null
function Get-StKey { if (-not $script:StKey) { $script:StKey = Get-RcStKey }; $script:StKey }
function Invoke-St($method, $path) {
    Invoke-RestMethod -Uri "$(Get-RcStUrl)$path" -Method $method -Headers @{ 'X-API-Key' = (Get-StKey) }
}
function Get-PhoneIp($last) {
    try {
        $c = (Invoke-St GET '/rest/system/connections').connections.$PhoneId
        if ($c.connected -and $c.address -match '(\d+\.\d+\.\d+\.\d+)') { return $Matches[1] }
    } catch {}
    return $last
}
function Adb { param([Parameter(ValueFromRemainingArguments)] $a) & $Adb @a 2>&1 }
function Find-OpenPorts($ip, $from, $to) {
    $open = @()
    for ($s = $from; $s -le $to; $s += 2000) {
        $batch = @(); $e = [Math]::Min($s + 1999, $to)
        foreach ($p in $s..$e) { $c = New-Object Net.Sockets.TcpClient; $batch += [pscustomobject]@{ p = $p; c = $c; t = $c.ConnectAsync($ip, $p) } }
        Start-Sleep -Milliseconds 400
        foreach ($b in $batch) { if ($b.t.Status -eq 'RanToCompletion' -and $b.c.Connected) { $open += $b.p }; $b.c.Close() }
    }
    $open
}
function To-Unix($dt) { [DateTimeOffset]::new($dt.ToUniversalTime()).ToUnixTimeSeconds() }
# Keeps a copy of a save about to be replaced or removed. Throws if the copy couldn't be made whole: the caller then
# leaves the save as it is (nothing is overwritten or removed without its copy).
function Save-Version($srcFile, $rel, $tag) {
    $rel = $rel -replace '/', '\'
    $dir = Join-Path "$HubDir\.stversions" (Split-Path $rel -Parent)
    New-Item -ItemType Directory -Force $dir -ErrorAction Stop | Out-Null
    $n = [IO.Path]::GetFileNameWithoutExtension($rel); $e = [IO.Path]::GetExtension($rel)
    $dest = Join-Path $dir ("{0}~{1:yyyyMMdd-HHmmss}{2}{3}" -f $n, (Get-Date), $tag, $e)
    Copy-Item -LiteralPath $srcFile $dest -Force -ErrorAction Stop
    if ((Get-Item -LiteralPath $dest -Force).Length -ne (Get-Item -LiteralPath $srcFile -Force).Length) { throw "the kept copy of $rel came out a different size" }
}
function Get-Md5File($path) { (Get-FileHash -LiteralPath $path -Algorithm MD5).Hash.ToLower() }
function Get-PhoneMd5($t, $rel) { ("$(Adb -s $t shell "md5sum '$PhoneDir/$rel'")" -replace '^\s*([0-9a-fA-F]{32}).*$', '$1').ToLower() }
# A save pulled from the phone goes onto the hub whole: copied beside it, then swapped in in one step (retried while
# Syncthing has the file open), then read back. Throws if it didn't land exactly as pulled.
function Put-HubFile($src, $dest, $stampUtc) {
    $tmp = "$dest.bridge-tmp"
    try {
        Copy-Item -LiteralPath $src $tmp -Force -ErrorAction Stop
        [IO.File]::SetLastWriteTimeUtc($tmp, $stampUtc)
        for ($try = 1; ; $try++) {
            try { if ([IO.File]::Exists($dest)) { [IO.File]::Replace($tmp, $dest, [NullString]::Value) } else { [IO.File]::Move($tmp, $dest) }; break }
            catch { if ($try -ge 12) { throw "couldn't put the new $([IO.Path]::GetFileName($dest)) in place: $($_.Exception.Message)" }; Start-Sleep -Milliseconds 500 }
        }
    } finally { if ([IO.File]::Exists($tmp)) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue } }
    if ((Get-Md5File $dest) -ne (Get-Md5File $src)) { throw "$([IO.Path]::GetFileName($dest)) on the hub doesn't read back as pulled" }
}

function Get-HubHash($path) {
    $i = Get-Item -LiteralPath $path -Force
    $key = "$path|$($i.LastWriteTimeUtc.Ticks)|$($i.Length)"
    if (-not $NasHash.ContainsKey($key)) { $NasHash[$key] = (Get-FileHash -LiteralPath $path -Algorithm MD5).Hash.ToLower() }
    $NasHash[$key]
}

function Send-Heartbeat($detail) {
    try { Invoke-RestMethod "$DashboardUrl/api/heartbeat" -Method Post -TimeoutSec 3 -ContentType 'application/json' -Headers @{ 'X-RetroCloud' = '1' } -Body (@{ id = 'dolphin'; detail = $detail } | ConvertTo-Json) | Out-Null } catch {}
}
# A running PowerShell keeps the old code in memory: when this file changes on disk, start a fresh copy and exit.
# A file caught half-copied (or a broken edit) would start a copy that dies at once: the running copy carries on until
# the new file reads whole.
$CodeStamp = (Get-Item -LiteralPath $PSCommandPath).LastWriteTimeUtc.Ticks
function Restart-IfUpdated {
    $now = (Get-Item -LiteralPath $PSCommandPath).LastWriteTimeUtc.Ticks
    if ($now -ne $CodeStamp -and $now -ne $script:BadStamp) {
        Start-Sleep -Seconds 2
        $errs = $null
        try { [void][System.Management.Automation.Language.Parser]::ParseFile($PSCommandPath, [ref]$null, [ref]$errs) } catch { $errs = @($_) }
        if ($errs) { Write-Log "the updated script doesn't read as PowerShell (line $($errs[0].Extent.StartLineNumber): $($errs[0].Message)): carrying on with the running version"; $script:BadStamp = $now; return }
        Write-Log "script updated on disk - restarting with the new version"
        Start-Process -FilePath 'conhost.exe' -ArgumentList "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`"" -WindowStyle Hidden
        exit 0
    }
}

# One copy at a time: two would push and pull the same saves over each other. A second copy (a restart racing the old
# one, the task started by hand) waits for the first to let go, or leaves quietly.
function Lock-Bridge {
    $m = New-Object Threading.Mutex($false, 'Global\RetroCloud-bridge-dolphin')
    $got = $false
    try { $got = $m.WaitOne([TimeSpan]::FromSeconds(30)) }
    catch {   # the last copy ended without letting go (a restart, a crash): it's this one's now
        if ($_.Exception -is [Threading.AbandonedMutexException] -or $_.Exception.InnerException -is [Threading.AbandonedMutexException]) { $got = $true } else { throw }
    }
    if (-not $got) { Write-Log "another copy of this bridge is already running: this one stops"; exit 0 }
    $script:BridgeLock = $m
}
Lock-Bridge

$st = $null
foreach ($f in @($State, "$State.bak")) {   # a damaged state file (a power cut while it was written): its .bak copy
    if (-not (Test-Path $f)) { break }
    try { $st = Get-Content -Raw $f | ConvertFrom-Json } catch { $st = $null }
    if ($st) { if ($f -ne $State) { Write-Log "the state file was damaged: carried on from its .bak copy" }; break }
    Write-Log "state load err ($([IO.Path]::GetFileName($f)))"
}
if (-not $st) { $st = [pscustomobject]@{ initialDone = $false; lastIp = $null } }
$Base = @{}   # rel path -> content hash when phone and hub last matched
$script:goneLast = @{}   # saves that looked deleted in the cloud on the last pass (kept across restarts)
if ($st.PSObject.Properties['gone'] -and $st.gone) { $st.gone.PSObject.Properties | ForEach-Object { $script:goneLast[$_.Name] = $true } }
if ($st.PSObject.Properties['hashes'] -and $st.hashes) { $st.hashes.PSObject.Properties | ForEach-Object { $Base[$_.Name] = $_.Value } }
$Offered = @{}   # rel -> the phone's save put on the hub as a conflict copy, waiting for (or just given) a choice
if ($st.PSObject.Properties['offered'] -and $st.offered) { $st.offered.PSObject.Properties | ForEach-Object { $Offered[$_.Name] = $_.Value } }
if (-not $PhoneId -or -not $PhoneSerial) {
    # No phone over ADB was set up (it's optional): the bridge stays running, so adding one later needs no restart
    # of anything but the bridge itself, and the dashboard shows why it's idle.
    Write-Log "no phone is set up for this bridge (setup wizard: Android phone over ADB): waiting"
    while ($true) { Restart-IfUpdated; Send-Heartbeat "no phone set up"; Start-Sleep -Seconds 60 }
}
Write-Log "bridge started (initialDone=$($st.initialDone), content-aware)"

while ($true) {
    Restart-IfUpdated
    Send-Heartbeat "phone bridge loop"
    # Watchdog: after a power cut the hub can boot before the hub, leaving the CloudSaves folders
    # errored until Syncthing's hourly rescan. Re-check any errored folder every cycle instead.
    try {
        $folders = Invoke-St GET '/rest/config/folders'
        foreach ($f in $folders) {
            if ((Invoke-St GET "/rest/db/status?folder=$($f.id)").state -eq 'error') {
                Invoke-St POST "/rest/db/scan?folder=$($f.id)" | Out-Null; Write-Log "watchdog: rescanned errored folder $($f.id)"
            }
        }
    } catch {}
    try {
        # Prefer Android's Wireless debugging (paired once; MacroDroid re-enables it on home Wi-Fi), which
        # listens on a random port advertised over mDNS. Fall back to legacy "adb tcpip 5555" mode.
        $ip = Get-PhoneIp $st.lastIp; $t = $null
        # The adb server auto-connects to paired phones it hears over mDNS and lists them by service
        # name (adb-<serial>-xxxx._adb-tls-connect._tcp) rather than ip:port - use one if it's live.
        $live = @(Adb devices | ForEach-Object { if ("$_" -match '^(\S+)\s+device$') { $Matches[1] } })
        $t = @($live | Where-Object { $_ -match '_adb-tls-connect' }) + @($live | Where-Object { $_ -like "${ip}:*" }) | Select-Object -First 1
        $cands = @(Adb mdns services | ForEach-Object { if ("$_" -match '_adb-tls-connect\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)') { $Matches[1] } })
        $cands = @($cands | Where-Object { $_ -like "${ip}:*" }) + @($cands) + @($st.lastTarget, $(if ($ip) { "${ip}:5555" })) | Where-Object { $_ } | Select-Object -Unique
        foreach ($c in $cands) {
            if ($t) { break }
            Adb connect $c | Out-Null
            if ((Adb -s $c get-state) -match '^device') { $t = $c; break }
        }
        if (-not $t) {
            # This PC's firewall (Public network profile) drops the phone's mDNS announcements, so when the
            # remembered port is stale, find Wireless debugging's random port by probing Android's
            # ephemeral range (32768-60999) directly - outbound only, ~10 s, and only on reconnects.
            foreach ($port in (Find-OpenPorts $ip 32768 60999)) {
                Adb connect "${ip}:$port" | Out-Null
                if ((Adb -s "${ip}:$port" get-state) -match '^device') { $t = "${ip}:$port"; Write-Log "found wireless debugging on port $port"; break }
            }
        }
        if (-not $t) { Start-Sleep 60; continue }
        # ADB may reach other phones too (any paired with this PC): only the admin's own, by its serial, gets these saves
        if ($script:provenTarget -ne $t) {
            $sn = ((Adb -s $t shell getprop ro.serialno) -join '').Trim()
            if ($sn -ne $PhoneSerial) {
                if ($script:refusedTarget -ne $t) { Write-Log "refusing $t : it isn't the admin's phone (serial '$sn'), nothing synced"; $script:refusedTarget = $t }
                Start-Sleep 60; continue
            }
            $script:provenTarget = $t
        }
        if (-not $st.PSObject.Properties['lastTarget']) { $st | Add-Member lastTarget $null }
        if ($st.lastTarget -ne $t) { Write-Log "connected to phone via $t"; $st.lastTarget = $t }
        if ($ip -ne $st.lastIp) { $st.lastIp = $ip }
        # Android keeps Dolphin's process cached after you leave a game, so "process alive" means nothing.
        # What matters is an open game screen (EmulationActivity, even paused or behind the lock screen):
        # while one exists the game holds its memory card in RAM, so we must not overwrite its files.
        $gameOpen = [bool]((Adb -s $t shell dumpsys activity activities) -match 'org\.dolphinemu\.dolphinemu/\S*Emulation')
        $phoneNow = [long]("$(Adb -s $t shell date +%s)".Trim())

        $phone = @{}
        Adb -s $t shell "cd '$PhoneDir' 2>/dev/null && find . -type f -exec stat -c '%Y|%s|%n' {} +" | ForEach-Object {
            $p = "$_".Trim() -split '\|', 3
            if ($p.Count -eq 3) { $rel = $p[2] -replace '^\./', ''; if ($rel -notmatch $Skip) { $phone[$rel] = @{ m = [long]$p[0]; s = [long]$p[1] } } }
        }
        # The hub copy must be listed in full, or nothing is done this pass: an empty or part listing (the hub not up yet
        # after a power cut, a dropped share) would make the phone's saves look deleted in the cloud.
        $listErr = $null; $hubItems = @()
        if ([IO.Directory]::Exists($HubDir)) { $hubItems = @(Get-ChildItem -LiteralPath $HubDir -Recurse -File -Force -ErrorAction SilentlyContinue -ErrorVariable listErr) }
        else { $listErr = @("the folder isn't there") }
        if ($listErr) {
            $why = "$($listErr[0])"
            if ($script:hubErr -ne $why) { Write-Log "can't read the GameCube saves on the hub ($why): nothing synced until it can"; $script:hubErr = $why }
            Send-Heartbeat "can't read the GameCube saves on the hub"
            Start-Sleep 60; continue
        }
        if ($script:hubErr) { Write-Log "the GameCube saves on the hub can be read again"; $script:hubErr = $null }
        $hub = @{}
        foreach ($i in $hubItems) {
            $rel = $i.FullName.Substring($HubDir.Length + 1) -replace '\\', '/'
            if ($rel -notmatch $Skip) { $hub[$rel] = @{ m = To-Unix $i.LastWriteTimeUtc; s = $i.Length; f = $i.FullName } }
        }
        $goneNow = @{}   # saves that look deleted in the cloud on this pass: removed from the phone only if still so next pass

        $changedHub = $false
        $onPhone = @{}   # rel -> 'current' (phone has the latest save) or 'behind' (newer one waiting for it)
        foreach ($rel in $phone.Keys) { $onPhone[$rel] = 'current' }
        foreach ($rel in @($phone.Keys + $hub.Keys | Sort-Object -Unique)) {
            $p = $phone[$rel]; $h = $hub[$rel]
            if ($p -and $h -and $p.s -eq $h.s -and [Math]::Abs($p.m - $h.m) -le $Tolerance) { continue }
            # Size or time differ - compare contents before trusting timestamps.
            $hp = $null; $hh = $null
            if ($p -and $h) {
                $hp = ("$(Adb -s $t shell "md5sum '$PhoneDir/$rel'")" -replace '^\s*([0-9a-fA-F]{32}).*$', '$1').ToLower()
                $hh = Get-HubHash $h.f
                if ($hp -match '^[0-9a-f]{32}$' -and $hp -eq $hh) {
                    $Base[$rel] = $hh
                    if (-not $gameOpen) { Adb -s $t shell "touch -m -d @$($h.m) '$PhoneDir/$rel'" | Out-Null }   # same save: align times so it isn't re-checked
                    continue
                }
            }
            $b = $Base[$rel]
            if (-not $h -and $p -and $b) {
                # Gone from the hub since they last matched, and the phone's copy is unchanged: it was deleted (the
                # dashboard's Delete, or on another device), so it goes from the phone too, never back up to the hub.
                $hp = Get-PhoneMd5 $t $rel
                if ($hp -eq $b) {
                    if ($gameOpen) { continue }
                    $goneNow[$rel] = $true
                    if (-not $script:goneLast[$rel]) { continue }   # must still be gone on the next pass
                    $tmp = Join-Path $Root 'tmp\phone-old.bin'
                    New-Item -ItemType Directory -Force (Join-Path $Root 'tmp') | Out-Null; Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
                    Adb -s $t pull "$PhoneDir/$rel" $tmp | Out-Null
                    if (-not (Test-Path -LiteralPath $tmp) -or (Get-Md5File $tmp) -ne $hp) { Write-Log "couldn't keep a copy of $rel before removing it: left on the phone"; continue }
                    try { Save-Version $tmp $rel '-phone' } catch { Write-Log "couldn't keep a copy of $rel before removing it ($($_.Exception.Message)): left on the phone"; continue }
                    Remove-Item -LiteralPath $tmp -Force
                    Adb -s $t shell "rm -f '$PhoneDir/$rel'" | Out-Null
                    $Base.Remove($rel); $onPhone.Remove($rel)
                    Write-Log "deleted on the hub -> removed from the phone too (a copy kept in .stversions): $rel"
                    continue
                }
            }
            $chosen = $false
            if ($p -and $h -and (-not $b -or ($hp -ne $b -and $hh -ne $b))) {
                # Two different saves and neither came from the other (they never matched, or both changed since they
                # last did): never decided by file time. The phone's goes on the hub beside the cloud's as a conflict
                # copy, and the game's page asks which to keep, as for two devices that saved at once.
                $dir = Split-Path $h.f -Parent; $stem = [IO.Path]::GetFileNameWithoutExtension($h.f); $ext = [IO.Path]::GetExtension($h.f)
                if (@(Get-ChildItem -LiteralPath $dir -File -Force -Filter "$stem.sync-conflict-*" -ErrorAction SilentlyContinue).Count) { $onPhone[$rel] = 'behind'; continue }   # waiting for the choice
                if ($Offered[$rel] -ne $hp) {
                    $tmp = Join-Path $Root 'tmp\offer.bin'
                    New-Item -ItemType Directory -Force (Join-Path $Root 'tmp') | Out-Null; Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
                    Adb -s $t pull "$PhoneDir/$rel" $tmp | Out-Null
                    if (-not (Test-Path -LiteralPath $tmp) -or (Get-Md5File $tmp) -ne $hp) { Write-Log "couldn't copy the phone's $rel to the hub to choose from: tried again next pass"; continue }
                    try { Put-HubFile $tmp (Join-Path $dir ("{0}.sync-conflict-{1:yyyyMMdd-HHmmss}-DOLPHIN{2}" -f $stem, (Get-Date), $ext)) ([DateTimeOffset]::FromUnixTimeSeconds($p.m).UtcDateTime) }
                    catch { Write-Log "couldn't put the phone's $rel on the hub to choose from ($($_.Exception.Message)): tried again next pass"; continue }
                    finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
                    $Offered[$rel] = $hp; $onPhone[$rel] = 'behind'
                    Write-Log "the phone and the hub have different saves of $rel (neither came from the other): both kept, choose on the dashboard"
                    continue
                }
                # the phone's save was offered and the choice is made (its copy is gone, the cloud's save didn't become
                # it): the cloud's save goes to the phone, the phone's kept in .stversions first as always
                $Offered.Remove($rel); $chosen = $true
            }
            $toHub = if (-not $h) { $true } elseif (-not $p) { $false } elseif ($chosen) { $false }
                     elseif ($b -and $hp -ne $b -and $hh -eq $b) { $true }    # only the phone changed
                     else { $false }                                          # only the hub changed
            if ($toHub -and ($phoneNow - $p.m) -lt 15) { continue }   # still being written - next cycle
            if (-not $toHub -and $gameOpen) { $onPhone[$rel] = 'behind'; continue }   # never overwrite under an open game
            if ($toHub) {
                $dest = Join-Path $HubDir ($rel -replace '/', '\'); $tmp = Join-Path $Root 'tmp\pull.bin'
                New-Item -ItemType Directory -Force (Join-Path $Root 'tmp') | Out-Null; Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
                New-Item -ItemType Directory -Force (Split-Path $dest -Parent) | Out-Null
                if (-not $hp) { $hp = Get-PhoneMd5 $t $rel }
                Adb -s $t pull "$PhoneDir/$rel" $tmp | Out-Null
                # only what the phone really holds goes to the cloud: a pull cut short (Wi-Fi dropping) is tried again next pass
                if (-not (Test-Path -LiteralPath $tmp) -or (Get-Md5File $tmp) -ne $hp) { Write-Log "pull failed or came back different from the phone's copy: $rel (tried again next pass)"; continue }
                try {
                    if ($h) { Save-Version $dest $rel '' }
                    Put-HubFile $tmp $dest ([DateTimeOffset]::FromUnixTimeSeconds($p.m).UtcDateTime)
                } catch { Write-Log "couldn't put $rel on the hub ($($_.Exception.Message)): tried again next pass"; continue }
                finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
                $Base[$rel] = Get-HubHash $dest
                $changedHub = $true; Write-Log "phone -> hub: $rel"
            } else {
                if ($p) {   # keep the phone copy we're about to replace (never replaced without it)
                    $tmp = Join-Path $Root 'tmp\phone-old.bin'
                    New-Item -ItemType Directory -Force (Join-Path $Root 'tmp') | Out-Null; Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
                    if (-not $hp) { $hp = Get-PhoneMd5 $t $rel }
                    Adb -s $t pull "$PhoneDir/$rel" $tmp | Out-Null
                    if (-not (Test-Path -LiteralPath $tmp) -or (Get-Md5File $tmp) -ne $hp) { Write-Log "couldn't keep a copy of the phone's $rel before replacing it: tried again next pass"; $onPhone[$rel] = 'behind'; continue }
                    try { Save-Version $tmp $rel '-phone' } catch { Write-Log "couldn't keep a copy of the phone's $rel before replacing it ($($_.Exception.Message)): tried again next pass"; $onPhone[$rel] = 'behind'; continue }
                    finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
                }
                $want = Get-HubHash $h.f
                Adb -s $t shell "mkdir -p '$PhoneDir/$($rel -replace '/?[^/]+$', '')'" | Out-Null
                Adb -s $t push $h.f "$PhoneDir/$rel" | Out-Null
                # it only counts once the phone holds exactly the cloud's save: a push cut short is tried again next pass
                if ((Get-PhoneMd5 $t $rel) -ne $want) { Write-Log "push didn't arrive whole: $rel (tried again next pass)"; $onPhone[$rel] = 'behind'; continue }
                Adb -s $t shell "touch -m -d @$($h.m) '$PhoneDir/$rel'" | Out-Null
                $Base[$rel] = $want
                $onPhone[$rel] = 'current'
                Write-Log "hub -> phone: $rel"
            }
        }
        $script:goneLast = $goneNow
        if ($changedHub) { try { Invoke-St POST "/rest/db/scan?folder=$FolderId" | Out-Null } catch {} }

        # Azahar (3DS) writes saves through Android's storage framework without bumping the file's
        # modified time, and 3DS save files never change size - so Syncthing on the phone, which
        # detects changes by time+size, never notices a new save. Compare contents with the hub
        # copy instead; where they differ but the times still match, touch the phone file so
        # Syncthing picks it up. Files Syncthing itself just delivered match the hub and are skipped.
        try {
            $az = @{}
            Adb -s $t shell "cd '$AzaharSdmc' 2>/dev/null && find 'Nintendo 3DS' -type f ! -path '*/.st*' ! -path '*/title/0004000e/*' ! -path '*/title/0004008c/*' ! -name '*.sync-conflict-*' -exec stat -c '%Y|%n' {} + ; echo '#md5'; find 'Nintendo 3DS' -type f ! -path '*/.st*' ! -path '*/title/0004000e/*' ! -path '*/title/0004008c/*' ! -name '*.sync-conflict-*' -exec md5sum {} +" | ForEach-Object -Begin { $md = $false } -Process {
                $l = "$_".Trim()
                if ($l -eq '#md5') { $md = $true }
                elseif (-not $md -and $l -match '^(\d+)\|(.+)$') { $az[$Matches[2]] = @{ m = [long]$Matches[1] } }
                elseif ($md -and $l -match '^([0-9a-f]{32})\s+(.+)$' -and $az.ContainsKey($Matches[2])) { $az[$Matches[2]].h = $Matches[1] }
            }
            foreach ($rel in $az.Keys) {
                $p = $az[$rel]; $nas = Join-Path $AzaharHub ($rel -replace '/', '\')
                $n = Get-Item -LiteralPath $nas -Force -ErrorAction SilentlyContinue
                if (-not $n -or -not $p.h) { continue }                                    # new file: Syncthing handles it
                if ([Math]::Abs((To-Unix $n.LastWriteTimeUtc) - $p.m) -gt $Tolerance) { continue }   # times differ: sync already pending
                $key = "$nas|$($n.LastWriteTimeUtc.Ticks)|$($n.Length)"
                if (-not $NasHash.ContainsKey($key)) { $NasHash[$key] = (Get-FileHash -LiteralPath $nas -Algorithm MD5).Hash.ToLower() }
                if ($NasHash[$key] -ne $p.h) {
                    Adb -s $t shell "touch '$AzaharSdmc/$rel'" | Out-Null
                    Write-Log "3DS: phone save changed without a new timestamp, nudged Syncthing: $rel"
                }
            }
        } catch { Write-Log "3DS check error: $_" }
        if (-not $st.initialDone) { $st.initialDone = $true; Write-Log "initial merge done" }
        if (-not $st.PSObject.Properties['hashes']) { $st | Add-Member hashes $null }
        $st.hashes = $Base
        if (-not $st.PSObject.Properties['offered']) { $st | Add-Member offered $null }
        $st.offered = $Offered
        if (-not $st.PSObject.Properties['gone']) { $st | Add-Member gone $null }
        $st.gone = $goneNow
        # What the phone holds, for the dashboard (the phone doesn't share this folder through Syncthing).
        if (-not $st.PSObject.Properties['phone']) { $st | Add-Member phone $null }
        $st.phone = @{ seen = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); files = $onPhone }
        # flushed to disk in full before it takes the file's place, then the same again as .bak (read if it's damaged)
        $bytes = (New-Object Text.UTF8Encoding $false).GetBytes(($st | ConvertTo-Json -Depth 4))
        foreach ($f in @($State, "$State.bak")) {
            $fs = [IO.File]::Open("$f.tmp", [IO.FileMode]::Create, [IO.FileAccess]::Write)
            try { $fs.Write($bytes, 0, $bytes.Length); $fs.Flush($true) } finally { $fs.Dispose() }
            if (Test-Path $f) { [IO.File]::Replace("$f.tmp", $f, [NullString]::Value) } else { [IO.File]::Move("$f.tmp", $f) }
        }
    } catch { Write-Log "error: $_" }
    Start-Sleep 60
}
