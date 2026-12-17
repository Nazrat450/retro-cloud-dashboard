# Shared logic for the Retro Cloud twin-save bridges (dot-sourced by each bridge).
#
# A "pair" is the same save in two formats (e.g. melonDS .sav and DraStic .dsv). Direction is decided by
# CONTENT against a remembered baseline, never by timestamps:
#   * same data                             -> record it as the baseline.
#   * one side changed to NEW data          -> copy it onto the other side.
#   * one side changed BACK to an older save -> stale write-back (an emulator saving the old copy it loaded
#                                              before the newest one arrived): rejected, and the current save
#                                              is pushed back over it.
#   * both sides changed to new data, or two different saves meet for the first time
#                                           -> a real conflict: the pair is HELD. Nothing is copied or overwritten;
#                                              a record in CloudSaves\_conflicts\held lets the dashboard show
#                                              both versions and the user picks one.
#   * a save the user picked on the dashboard (a conflict answer, or a save slot made active) carries a marker
#     in CloudSaves\_conflicts\chosen\<bridge>: while the file still holds exactly that data it wins, even if
#     it looks like an older save.
# Whatever gets overwritten is always copied to the hub backup folder first, so no save is ever lost.
# Hashes are always taken from a fresh read of the file - never from cached network metadata, which the
# Windows SMB client can serve stale for several seconds.

$script:HistoryDepth = 12   # older versions remembered per pair, for stale write-back detection
$script:KeepBackups  = 25   # backups kept per save file
$script:BusyTries    = 12   # a save another program has open (Syncthing hashing it, an emulator closing) is tried
$script:BusyWaitMs   = 500  #   again this often before the pass gives up on that pair until the next one
$script:heldSig = @{}; $script:heldLogged = @{}
$script:PairErrors = @{}    # pair -> what went wrong with it on its last look (cleared once it syncs again)
if (-not $ConflictRoot) { $ConflictRoot = Join-Path (Split-Path (Split-Path $BackupDir)) '_conflicts' }   # CloudSaves\_conflicts

# ---- everyone's saves: the admin's folders (set at the top of each bridge), then each other person's, from the list the
# dashboard writes (dashboard\data\spaces.json). A person's folders have the same names under CloudSaves-Users\<id>, their
# Syncthing folder ids end in @<id>, and their pairs are remembered as "<id>|<name>", so nobody's saves ever mix.
if (-not $SpacesFile) { $SpacesFile = Join-Path (Split-Path $StateFile) 'dashboard\data\spaces.json' }
if (-not $SpaceDirs) { $SpaceDirs = @('Dir') }   # the bridge's folder variables that move with the person
function Get-Spaces {
    if (-not $script:HomeSpace) {
        $script:HomeSpace = @{ id = ''; prefix = ''; FolderId = $FolderId; BackupDir = $BackupDir; ConflictRoot = $ConflictRoot; Dirs = @{} }
        foreach ($v in $SpaceDirs) { $script:HomeSpace.Dirs[$v] = Get-Variable -Name $v -Scope Script -ValueOnly }
    }
    $out = @($script:HomeSpace)
    $homeRoot = Split-Path (Split-Path $script:HomeSpace.BackupDir)   # CloudSaves
    $j = $null
    if (Test-Path -LiteralPath $SpacesFile) { try { $j = Get-Content -LiteralPath $SpacesFile -Raw | ConvertFrom-Json } catch {} }
    foreach ($sp in @($j.spaces)) {
        if (-not $sp -or $sp.id -notmatch '^[a-z0-9]+$' -or -not $sp.root) { continue }
        $s = @{ id = $sp.id; prefix = "$($sp.id)|"; FolderId = "$($script:HomeSpace.FolderId)@$($sp.id)"
                BackupDir = Join-Path $sp.root ('_backups\' + (Split-Path $script:HomeSpace.BackupDir -Leaf)); ConflictRoot = Join-Path $sp.root '_conflicts'; Dirs = @{} }
        foreach ($v in $SpaceDirs) {
            $d = $script:HomeSpace.Dirs[$v]
            if (-not $d.StartsWith($homeRoot, [StringComparison]::OrdinalIgnoreCase)) { $s = $null; break }   # not under CloudSaves: the admin's alone
            $s.Dirs[$v] = $sp.root.TrimEnd('\') + $d.Substring($homeRoot.Length)
        }
        if ($s) { $out += $s }
    }
    return $out
}
function Use-Space($s) {
    Set-Variable -Name FolderId -Value $s.FolderId -Scope Script
    Set-Variable -Name BackupDir -Value $s.BackupDir -Scope Script
    Set-Variable -Name ConflictRoot -Value $s.ConflictRoot -Scope Script
    foreach ($v in $s.Dirs.Keys) { Set-Variable -Name $v -Value $s.Dirs[$v] -Scope Script }
}

function Write-Log($msg) {
    Add-Content -Path $Log -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $msg)
    if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 1MB) { Move-Item $Log "$Log.old" -Force }
}

function Send-Heartbeat($detail) {
    if (-not $DashboardUrl) { return }
    if ($script:lastBeat -and ((Get-Date) - $script:lastBeat).TotalSeconds -lt 50) { return }
    $script:lastBeat = Get-Date
    # a pair that failed on its last look shows on the dashboard, not only in the log (the bridge itself is still running)
    $n = $script:PairErrors.Count
    if ($n) { $detail = "$detail · $n $(if ($n -eq 1) { 'save' } else { 'saves' }) couldn't be synced on the last pass (see the log)" }
    try {
        Invoke-RestMethod "$DashboardUrl/api/heartbeat" -Method Post -TimeoutSec 3 -ContentType 'application/json' `
            -Headers @{ 'X-RetroCloud' = '1' } -Body (@{ id = $BridgeId; detail = $detail } | ConvertTo-Json) | Out-Null
    } catch {}
}

# A line in the game's save history on the dashboard (what a bridge did to which copy, and why).
$script:WhyText = @{ replaced = ''; new = ' (it was missing)'; stale = ' (it had gone back to an older save, which was refused)'
                     chosen = ' (your choice on the dashboard)'; 'older-save' = ' (it had the higher save number)' }
function Send-Event($path, $text) {
    if (-not $DashboardUrl -or -not $FolderId) { return }
    try {
        Invoke-RestMethod "$DashboardUrl/api/event" -Method Post -TimeoutSec 3 -ContentType 'application/json' `
            -Headers @{ 'X-RetroCloud' = '1' } -Body (@{ folder = $FolderId; path = $path; kind = 'bridge'; text = $text } | ConvertTo-Json) | Out-Null
    } catch {}
}

# Self-update: when this bridge's script (or this core file) changes on disk, start a fresh copy and exit,
# so a deploy takes effect without rebooting the hub (a running PowerShell keeps the old code in memory).
$script:CorePath = $PSCommandPath   # this file, captured while it is being dot-sourced
function Restart-IfUpdated($mainScript) {
    $files = @($mainScript, $script:CorePath) | Where-Object { $_ } | Select-Object -Unique
    if (-not $script:StartStamp) { $script:StartStamp = ($files | ForEach-Object { (Get-Item -LiteralPath $_).LastWriteTimeUtc.Ticks }) -join '|'; return }
    $nowStamp = ($files | ForEach-Object { try { (Get-Item -LiteralPath $_).LastWriteTimeUtc.Ticks } catch { 0 } }) -join '|'
    if ($nowStamp -ne $script:StartStamp -and $nowStamp -ne $script:BadStamp) {
        Start-Sleep -Seconds 2   # let the deploy finish writing every file
        # A file caught half-copied (or a broken edit) would start a copy that dies at once and leaves no bridge running
        # until the next logon: the running copy carries on, and the new one starts once the files read whole.
        $bad = @(foreach ($f in $files) {
            $errs = $null
            try { [void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$null, [ref]$errs) } catch { $errs = @($_) }
            if ($errs) { "$([IO.Path]::GetFileName($f)) line $($errs[0].Extent.StartLineNumber): $($errs[0].Message)" }
        })
        if ($bad) {
            if ($script:BadStamp -ne $nowStamp) { Write-Log "the updated script doesn't read as PowerShell ($($bad -join '; ')): carrying on with the running version"; $script:BadStamp = $nowStamp }
            return
        }
        Write-Log "script updated on disk - restarting with the new version"
        Start-Process -FilePath 'conhost.exe' -ArgumentList "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$mainScript`"" -WindowStyle Hidden
        exit 0
    }
}

function Load-State {
    # A damaged state file (a power cut in the middle of writing it) is read from the .bak copy Save-State writes with it.
    $h = @{}
    if (Test-Path $StateFile) {
        foreach ($f in @($StateFile, "$StateFile.bak")) {
            if (-not (Test-Path $f)) { continue }
            try {
                $o = Get-Content $f -Raw | ConvertFrom-Json
                if ($null -eq $o) { throw "empty" }
                foreach ($p in $o.PSObject.Properties) {
                    if ($p.Value -is [string]) { $h[$p.Name] = @{ base = $p.Value; hist = @() } }   # older single-hash format
                    else { $h[$p.Name] = @{ base = $p.Value.base; hist = @($p.Value.hist); basep = $p.Value.basep; held = [bool]$p.Value.held   # held: a conflict open before a restart still clears itself
                                            heldh = @($p.Value.heldh | Where-Object { $_ }) } }   # heldh: the two saves it was held with
                }
                if ($f -ne $StateFile) { Write-Log "the state file was damaged: carried on from its .bak copy" }
                break
            } catch { $h = @{}; Write-Log "state load err ($([IO.Path]::GetFileName($f))): $_" }
        }
    }
    return $h
}

function Save-State($s) {
    # Flushed to disk in full before it takes the file's place (a power cut can't leave it damaged), then the same
    # again as .bak, for Load-State if the file is ever damaged all the same.
    try {
        $bytes = (New-Object Text.UTF8Encoding $false).GetBytes(($s | ConvertTo-Json -Depth 4))
        foreach ($f in @($StateFile, "$StateFile.bak")) {
            $fs = [IO.File]::Open("$f.tmp", [IO.FileMode]::Create, [IO.FileAccess]::Write)
            try { $fs.Write($bytes, 0, $bytes.Length); $fs.Flush($true) } finally { $fs.Dispose() }
            if (Test-Path $f) { [IO.File]::Replace("$f.tmp", $f, [NullString]::Value) } else { [IO.File]::Move("$f.tmp", $f) }
        }
    } catch { Write-Log "state save err: $_" }
}

function Set-Base($key, $hash) {
    $e = $script:state[$key]
    if (-not $e) { $script:state[$key] = @{ base = $hash; hist = @() }; $script:dirty = $true; return }
    if ($e.base -eq $hash) { return }
    if ($e.base) { $e.hist = @(@($e.base) + @($e.hist | Where-Object { $_ -ne $hash -and $_ -ne $e.base }) | Select-Object -First $script:HistoryDepth) }
    $e.base = $hash
    $script:dirty = $true
}

function Get-Hash([byte[]]$bytes) {
    $md5 = [Security.Cryptography.MD5]::Create()
    [BitConverter]::ToString($md5.ComputeHash($bytes)).Replace('-', '')
}

# ---- conflicts the user settles on the dashboard
function Get-PathId($text) { Get-Hash ([Text.Encoding]::UTF8.GetBytes($text.ToLowerInvariant().Replace('/', '\'))) }
function Get-ChosenFile($path) { Join-Path $ConflictRoot "chosen\$BridgeId\$(Get-PathId $path).json" }
function Test-Chosen($path) {
    $m = Get-ChosenFile $path
    if (-not (Test-Path -LiteralPath $m) -or -not (Test-Path -LiteralPath $path)) { return $false }
    try { $o = Get-Content -LiteralPath $m -Raw | ConvertFrom-Json } catch { return $false }
    return ($o.md5 -eq (Get-Hash ([IO.File]::ReadAllBytes($path))))
}
function Clear-Chosen($path) { Remove-Item -LiteralPath (Get-ChosenFile $path) -Force -ErrorAction SilentlyContinue }
# Has the other copy been saved since the user's choice ($otherHash: its data now)? Then that's new progress and the
# choice is done. Decided by content: any save the pair already knew (the agreed one, older ones, the two it was held
# with) isn't new. A device's clock can be wrong, so its file time is only used when nothing at all is remembered
# (or a conflict held before the two held saves were remembered).
function Test-NewSinceChoice($chosenPath, $otherItem, $otherHash, $e) {
    $known = @()
    if ($e) { $known = @(@($e.base) + @($e.hist) + @($e.heldh) | Where-Object { $_ }) }
    if ($known.Count -and -not ($e.held -and -not @($e.heldh | Where-Object { $_ }).Count)) { return ($known -notcontains $otherHash) }
    return ($otherItem.LastWriteTimeUtc -gt (Get-ChosenTime $chosenPath).AddSeconds(5))
}
# When the choice was made (its "at", else the marker file's own time)
function Get-ChosenTime($path) {
    $m = Get-ChosenFile $path
    try { $o = Get-Content -LiteralPath $m -Raw | ConvertFrom-Json; if ($o.at) { return ([DateTimeOffset]::Parse($o.at)).UtcDateTime } } catch { }
    try { return (Get-Item -LiteralPath $m -Force).LastWriteTimeUtc } catch { return [DateTime]::UtcNow }
}
function Get-HeldFile($key) { Join-Path $ConflictRoot ("held\{0}-{1}.json" -f $BridgeId, (Get-PathId $key).Substring(0, 16)) }
function Set-Held($key, $versions, $reason = $null) {
    $p = Get-HeldFile $key
    $sig = ($versions | ForEach-Object { $_.hash }) -join '|'
    if ($script:heldSig[$key] -eq $sig -and (Test-Path -LiteralPath $p)) { return }
    $old = $null
    if (Test-Path -LiteralPath $p) { try { $old = Get-Content -LiteralPath $p -Raw | ConvertFrom-Json } catch {} }
    $now = (Get-Date).ToUniversalTime().ToString('o')
    $rec = [ordered]@{ id = [IO.Path]::GetFileNameWithoutExtension($p); bridge = $BridgeId; folder = $FolderId; key = $key
                       created = $(if ($old) { $old.created } else { $now }); updated = $now; versions = @($versions); reason = $reason }
    New-Item -ItemType Directory -Force -Path (Split-Path $p) | Out-Null
    Write-FileSafe $p ($rec | ConvertTo-Json -Depth 5)
    $script:heldSig[$key] = $sig
}
function Clear-Held($key) {
    $p = Get-HeldFile $key
    if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; Write-Log "$key : conflict settled" }
    $script:heldSig.Remove($key); $script:heldLogged.Remove($key)
    if ($script:state[$key]) { $script:state[$key].held = $false; $script:state[$key].heldh = @() }
}
function New-Version($vid, $side, $item, $hash, $progress) {
    [ordered]@{ vid = $vid; label = $side.label; path = $side.path; copy = $null; hash = $hash; size = $item.Length
                modified = $item.LastWriteTimeUtc.ToString('o'); progress = $progress }
}

# A save's backups, newest first by the time in their names (a copied file keeps the save's own file time, which
# came from whichever device wrote it, so that can't say which backup is newest).
function Get-Backups($stem, $ext) {
    @(Get-ChildItem -LiteralPath $BackupDir -File -Force -Filter "$stem~*$ext" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name.EndsWith($ext, [StringComparison]::OrdinalIgnoreCase) -and $_.Name.Substring($stem.Length) -match '^~(\d{8}-\d{6})~' } |
        Sort-Object @{ e = { $_.Name.Substring($stem.Length + 1, 15) }; Descending = $true }, @{ e = { $_.LastWriteTimeUtc }; Descending = $true })
}

# Copies a save into the backups before it's overwritten. Returns $true once it's safely there (or there was nothing to
# keep), $false if it couldn't be: the caller then leaves the save alone - nothing is overwritten without its backup.
# Written under a temporary name and renamed when whole, so a copy cut short never looks like a backup. A save that's
# exactly the newest backup already (an emulator writing the same old save back again and again) isn't kept twice.
function Backup-File($path, $tag) {
    if (-not [IO.File]::Exists($path)) { return $true }
    $part = $null
    try {
        New-Item -ItemType Directory -Force -Path $BackupDir -ErrorAction Stop | Out-Null
        [byte[]]$data = [IO.File]::ReadAllBytes($path)
        $stem = [IO.Path]::GetFileNameWithoutExtension($path); $ext = [IO.Path]::GetExtension($path)
        $olds = Get-Backups $stem $ext
        if ($olds.Count -and $olds[0].Length -eq $data.Length -and (Get-Hash ([IO.File]::ReadAllBytes($olds[0].FullName))) -eq (Get-Hash $data)) { return $true }
        $ts = '{0:yyyyMMdd-HHmmss}' -f (Get-Date)
        $dest = Join-Path $BackupDir ("{0}~{1}~{2}{3}" -f $stem, $ts, $tag, $ext)
        for ($n = 2; Test-Path -LiteralPath $dest; $n++) { $dest = Join-Path $BackupDir ("{0}~{1}~{2}-{3}{4}" -f $stem, $ts, $tag, $n, $ext) }   # never overwrite an earlier backup
        $part = "$dest.part"
        $fs = [IO.File]::Open($part, [IO.FileMode]::Create, [IO.FileAccess]::Write)
        try { $fs.Write($data, 0, $data.Length); $fs.Flush($true) } finally { $fs.Dispose() }
        [IO.File]::Move($part, $dest); $part = $null
        if ((Get-Item -LiteralPath $dest -Force).Length -ne $data.Length) { throw "the backup came out a different size" }
        Get-Backups $stem $ext | Select-Object -Skip $script:KeepBackups | Remove-Item -Force -ErrorAction SilentlyContinue
        return $true
    } catch {
        if ($part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
        Write-Log "couldn't back up $([IO.Path]::GetFileName($path)) ($($_.Exception.Message)): it's left as it is"
        return $false
    }
}

# Writes a small file of ours (a conflict record, a list for the dashboard) whole or not at all: flushed to disk under
# a temporary name, then swapped in. No BOM unless asked: Python reads these.
function Write-FileSafe($path, [string]$text, [switch]$Bom) {
    [byte[]]$bytes = (New-Object Text.UTF8Encoding $false).GetBytes($text)
    if ($Bom) { [byte[]]$bytes = @([byte]0xEF, [byte]0xBB, [byte]0xBF) + $bytes }
    $fs = [IO.File]::Open("$path.tmp", [IO.FileMode]::Create, [IO.FileAccess]::Write)
    try { $fs.Write($bytes, 0, $bytes.Length); $fs.Flush($true) } finally { $fs.Dispose() }
    for ($try = 1; ; $try++) {
        try {
            if ([IO.File]::Exists($path)) { [IO.File]::Replace("$path.tmp", $path, [NullString]::Value) } else { [IO.File]::Move("$path.tmp", $path) }
            return
        } catch { if ($try -ge $script:BusyTries) { Remove-Item -LiteralPath "$path.tmp" -Force -ErrorAction SilentlyContinue; throw }; Start-Sleep -Milliseconds $script:BusyWaitMs }
    }
}

# ---- the bad-save guard: a copy that's empty, or blank where its twin has data, is never copied over
# a good one; it's held back for the dashboard to show, with the reason. (Twins can differ in length - an N64
# EEPROM is stored at different sizes - so a cut-short copy is caught by the dashboard against the same file.)
function Test-Blank([byte[]]$d) {
    if (-not $d -or $d.Length -eq 0) { return $false }
    if ($d[0] -ne 0 -and $d[0] -ne 0xFF) { return $false }
    $fill = New-Object byte[] $d.Length
    if ($d[0] -eq 0xFF) { for ($i = 0; $i -lt $fill.Length; $i++) { $fill[$i] = 0xFF } }
    return (Get-Hash $d) -eq (Get-Hash $fill)
}
function Get-SaveProblem([byte[]]$d, [byte[]]$good) {
    if ($null -eq $d -or $d.Length -eq 0) { return "it's empty" }
    if ($null -eq $good -or $good.Length -eq 0 -or (Test-Blank $good)) { return $null }   # nothing good to lose
    if (Test-Blank $d) { return "it's blank: every byte is the same, with no save data in it" }
    return $null
}

# ---- Game Boy cartridge clocks: VBA-M and mGBA put the clock (44 or 48 bytes) after the battery RAM, which is a
# multiple of 512 bytes; Gambatte (RetroArch) keeps it in a separate .rtc file and writes just the RAM. The twins are
# compared on the RAM alone (so a copy that only differs in its clock bytes isn't new progress, and an old save written
# back with a fresh clock is still recognised as old), the .srm gets just the RAM, and a .sav keeps its own clock.
function Get-GbRtcLength([byte[]]$d) {
    if (-not $d) { return 0 }
    $t = $d.Length % 512
    if (($t -eq 44 -or $t -eq 48) -and $d.Length -gt $t) { return $t }
    return 0
}
function Get-GbRam([byte[]]$d) {
    $t = Get-GbRtcLength $d
    if ($t -eq 0) { return ,$d }
    $r = New-Object byte[] ($d.Length - $t); [Array]::Copy($d, $r, $r.Length)
    return ,$r
}
# Pokemon Red/Blue/Yellow and Gold/Silver/Crystal rewrite the start of their battery RAM (sprite buffers and scratch
# space, not save data) just by being opened, so two copies that differ only there are the same save: compared without
# it. Only for a save that passes the game's own checksum (Gen 1: 0x2598-0x3522, its 8-bit sum at 0x3523; Gen 2: the
# 16-bit sum of 0x2009-0x2D68 at 0x2D69 for Gold/Silver, of 0x2009-0x2B82 at 0x2D0D for Crystal), never another game.
function Get-PokeScratch([byte[]]$r) {
    if (-not $r -or $r.Length -lt 0x8000) { return 0 }
    $s = 0; for ($i = 0x2598; $i -le 0x3522; $i++) { $s += $r[$i] }
    if (((-bnot $s) -band 0xFF) -eq $r[0x3523]) { return 0x598 }
    foreach ($c in @(@(0x2D68, 0x2D69), @(0x2B82, 0x2D0D))) {
        $s = 0; for ($i = 0x2009; $i -le $c[0]; $i++) { $s += $r[$i] }
        if (($s -band 0xFFFF) -eq ($r[$c[1]] + 256 * $r[$c[1] + 1])) { return 0x600 }
    }
    return 0
}
function Get-GbCompareHash([byte[]]$d) {
    [byte[]]$r = Get-GbRam $d
    $n = Get-PokeScratch $r
    if ($n -eq 0) { return (Get-Hash $r) }
    [byte[]]$c = $r.Clone(); [Array]::Clear($c, 0, $n)
    return (Get-Hash $c)
}
$GbSav = @{
    canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    hash  = { param([byte[]]$d) Get-GbCompareHash $d }
    oldHash = { param([byte[]]$d) Get-Hash (Get-GbRam $d) }
    write = { param([byte[]]$data, $p, $stamp)
        [byte[]]$ram = Get-GbRam $data
        [byte[]]$old = if (Test-Path -LiteralPath $p) { [IO.File]::ReadAllBytes($p) } else { $null }
        $t = Get-GbRtcLength $old
        [byte[]]$out = $ram
        if ($t -gt 0) {   # keep this .sav's own clock
            $out = New-Object byte[] ($ram.Length + $t)
            [Array]::Copy($ram, $out, $ram.Length); [Array]::Copy($old, $old.Length - $t, $out, $ram.Length, $t)
        } elseif ((Get-GbRtcLength $data) -gt 0) { $out = $data }   # it had none: take the incoming one's
        Write-Bytes $out $p $stamp }
}
$GbSrm = @{
    canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    hash  = { param([byte[]]$d) Get-GbCompareHash $d }
    oldHash = { param([byte[]]$d) Get-Hash (Get-GbRam $d) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes (Get-GbRam $data) $p $stamp }
}

# Puts a save in place whole: written beside it and flushed to disk, then swapped in in one step ([IO.File]::Replace
# keeps the hub's hidden mark on a save; there's never a moment with no save there). A save that wasn't there when the
# pass looked ($script:WriteNew) is only moved in if nothing has appeared there since. The swap is refused while another
# program has the save open (Syncthing hashing it, an emulator closing), so it's tried again for a few seconds. Then the
# save is read back: anything that didn't land exactly as sent throws, and the pair isn't recorded as in step.
function Write-Bytes([byte[]]$bytes, $to, [datetime]$stampUtc) {
    $tmp = "$to.bridge-tmp"
    try {
        $fs = [IO.File]::Open($tmp, [IO.FileMode]::Create, [IO.FileAccess]::Write)
        try { $fs.Write($bytes, 0, $bytes.Length); $fs.Flush($true) } finally { $fs.Dispose() }
        [IO.File]::SetLastWriteTimeUtc($tmp, $stampUtc)
        for ($try = 1; ; $try++) {
            try {
                if ([IO.File]::Exists($to)) {
                    if ($script:WriteNew) { throw "a $([IO.Path]::GetFileName($to)) appeared while this pass was making it" }
                    [IO.File]::Replace($tmp, $to, [NullString]::Value)
                } else { [IO.File]::Move($tmp, $to) }
                break
            } catch {
                if ($script:WriteNew -or $try -ge $script:BusyTries) { throw "couldn't put the new $([IO.Path]::GetFileName($to)) in place: $($_.Exception.Message)" }
                Start-Sleep -Milliseconds $script:BusyWaitMs
            }
        }
    } finally { if ([IO.File]::Exists($tmp)) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue } }
    [byte[]]$back = [IO.File]::ReadAllBytes($to)
    if ($back.Length -ne $bytes.Length -or (Get-Hash $back) -ne (Get-Hash $bytes)) { throw "$([IO.Path]::GetFileName($to)) doesn't read back as it was written" }
}

# A save's file, or $null when it isn't there. When it can't be told - the hub not answering - it throws: a save that
# can't be seen is never taken for a missing one (that would copy the other side over it).
function Get-SaveItem($path) {
    try { return Get-Item -LiteralPath $path -Force -ErrorAction Stop }
    catch [System.Management.Automation.ItemNotFoundException] {
        $dir = Split-Path $path
        if ([IO.Directory]::Exists($dir) -or [IO.Directory]::Exists((Split-Path $dir))) { return $null }
        throw "can't reach the folder of $([IO.Path]::GetFileName($path)) just now"
    }
}

# Sync one pair. $a/$b are hashtables: @{ path; read = {param($p) bytes of save data}; write = {param($dataBytes,$path,$stampUtc)}; label; canWrite }
# Optional per side: present = {param($p) $true if the file holds this save} (a file can exist without it, e.g. one
# save type inside a multi-type file) and hash = {param($bytes) comparison hash} (both sides must use the same one).
# Returns $true if it wrote anything. A pair that can't be read or written this pass (a file held open, the hub
# dropping out) is logged and left for the next pass; the bridge's other saves carry on.
function Sync-Twins($key, $a, $b) {
    try {
        $r = Sync-TwinsCore $key $a $b
        if ($script:PairErrors.ContainsKey($key)) { $script:PairErrors.Remove($key); Write-Log "$key : synced again" }
        return $r
    } catch {
        $msg = "$($_.Exception.Message)"
        if ($script:PairErrors[$key] -ne $msg) { Write-Log "$key : couldn't be synced this pass ($msg): tried again next pass" }
        $script:PairErrors[$key] = $msg
        return $false
    } finally { $script:WriteNew = $false }
}

function Sync-TwinsCore($key, $a, $b) {
    $now = [DateTime]::UtcNow
    $ra = Get-SaveItem $a.path; $rb = Get-SaveItem $b.path   # what is there (whether or not it holds this save)
    $sa = if ($ra) { "$($ra.Length)|$($ra.LastWriteTimeUtc.Ticks)" }; $sb = if ($rb) { "$($rb.Length)|$($rb.LastWriteTimeUtc.Ticks)" }
    $ia = $ra; $ib = $rb
    if ($ia -and $a.present -and -not (& $a.present $a.path)) { $ia = $null }
    if ($ib -and $b.present -and -not (& $b.present $b.path)) { $ib = $null }
    if (-not $ia -and -not $ib) { return $false }
    # both are there: whatever looked missing before was a blip, so a later blip starts its 5 s over
    if ($ia -and $ib -and $script:missingSince) { $script:missingSince.Remove("$key|$($a.path)"); $script:missingSince.Remove("$key|$($b.path)") }
    # A file dated in the future (a device whose clock is in local time, like the 3DS) would look "still being
    # written" for ever and never sync: it's re-dated to now, then synced from the next pass as usual.
    foreach ($i in @($ia, $ib)) {
        if ($i -and ($i.LastWriteTimeUtc - $now).TotalMinutes -gt 2) {
            Write-Log "$key : $($i.Name) was dated in the future ($($i.LastWriteTimeUtc.ToString('u'))): re-dated to now"
            try { $i.LastWriteTimeUtc = $now } catch { }
        }
    }
    foreach ($i in @($ia, $ib)) { if ($i -and ($now - $i.LastWriteTimeUtc).TotalMilliseconds -lt $SettleMs) { return $false } }

    # Cheap skip: nothing about either file changed since we last confirmed the pair in sync.
    $sig = "$($ia.LastWriteTimeUtc.Ticks)|$($ia.Length)|$($ib.LastWriteTimeUtc.Ticks)|$($ib.Length)"
    $e = $script:state[$key]
    if ($e -and $e.sig -eq $sig -and $script:sigTime[$key] -and ($now - $script:sigTime[$key]).TotalSeconds -lt 60) {
        if (-not $e.held -or (Test-Path -LiteralPath (Get-HeldFile $key))) { return $false }   # a held pair the dashboard just settled is looked at at once
    }

    [byte[]]$da = if ($ia) { & $a.read $a.path } else { $null }
    [byte[]]$db = if ($ib) { & $b.read $b.path } else { $null }
    $ha = if ($ia) { if ($a.hash) { & $a.hash $da } else { Get-Hash $da } } else { $null }
    $hb = if ($ib) { if ($b.hash) { & $b.hash $db } else { Get-Hash $db } } else { $null }
    if ($e -and $e.base -and $e.base -ne $ha -and $e.base -ne $hb) {
        # remembered from before the way a side is compared changed (Pokemon Gen 1/2 scratch, 12 Dec 2026): the side
        # that still holds that save gives the remembered one in today's terms, so the pair isn't taken for both changed
        if ($ia -and $a.oldHash -and (& $a.oldHash $da) -eq $e.base) { $e.base = $ha; $script:dirty = $true }
        elseif ($ib -and $b.oldHash -and (& $b.oldHash $db) -eq $e.base) { $e.base = $hb; $script:dirty = $true }
    }

    $pa = $null; $pb = $null
    if ($ha -and $ha -eq $hb) {
        if (-not $e -or $e.sig -ne $sig -or $e.held) {   # the pair just came together: any choice or conflict is done
            Clear-Chosen $a.path; Clear-Chosen $b.path
            if ($e -and $e.held) { Clear-Held $key }
        }
        Set-Base $key $ha; $script:state[$key].sig = $sig; $script:sigTime[$key] = $now
        if ($ProgressOf) { $script:state[$key].basep = & $ProgressOf $da }
        return $false
    }
    $base = if ($e) { $e.base } else { $null }
    $hist = if ($e) { @($e.hist) } else { @() }

    function Copy-Side($from, $fromData, $fromHash, $fromItem, $to, $why) {
        if (-not $to.canWrite) { return $false }
        if (-not (Backup-File $to.path $why)) { return $false }   # never overwritten without its backup
        # The copy about to be replaced must still be the one this pass read: one that arrived meanwhile (a device's
        # new save, delivered by Syncthing) is new progress, and is looked at again next pass instead of overwritten.
        $seen = if ($to.path -eq $a.path) { $sa } else { $sb }
        $cur = Get-SaveItem $to.path
        if ($seen -ne $(if ($cur) { "$($cur.Length)|$($cur.LastWriteTimeUtc.Ticks)" })) {
            Write-Log "$key : the $($to.label) copy changed while this pass was looking at it: left for the next pass"
            return $false
        }
        $script:WriteNew = -not $seen
        & $to.write $fromData $to.path $fromItem.LastWriteTimeUtc
        $script:WriteNew = $false
        Write-Log "$key : $($from.label) -> $($to.label) ($why)"
        Send-Event $to.path "The $($to.label) copy was brought up to date from the $($from.label) copy$($script:WhyText[$why])"
        Set-Base $key $fromHash
        if ($ProgressOf) { $script:state[$key].basep = & $ProgressOf $fromData }
        if ($script:state[$key].held) { Clear-Held $key }
        return $true
    }
    function Hold($why, $bad = $null) {
        Set-Held $key @((New-Version 'a' $a $ia $ha $pa), (New-Version 'b' $b $ib $hb $pb)) $bad
        if (-not $script:state[$key]) { $script:state[$key] = @{ base = $null; hist = @() } }
        $script:state[$key].held = $true; $script:state[$key].sig = $sig; $script:sigTime[$key] = $now; $script:dirty = $true
        $script:state[$key].heldh = @(@($ha, $hb) | Where-Object { $_ })   # so a choice between these two isn't taken for new progress
        if (-not $script:heldLogged[$key]) { Write-Log "$key : $why - held, nothing overwritten; choose on the dashboard"; $script:heldLogged[$key] = $true }
        return $false
    }

    # A twin that looks missing must still be missing on the next pass (>= 5 s later) before we create it:
    # right after boot the hub can briefly report files that do exist as absent.
    if (-not ($ia -and $ib)) {
        $goneSide = if ($ia) { $b } else { $a }; $gone = "$key|$($goneSide.path)"
        if (-not $script:missingSince) { $script:missingSince = @{} }
        if (-not $script:missingSince[$gone]) { $script:missingSince[$gone] = $now; return $false }
        $gi = Get-SaveItem $goneSide.path   # throws if it can't be told: the hub not answering is never "missing"
        $back = $gi -and (-not $goneSide.present -or (& $goneSide.present $goneSide.path))
        if ($back) { $script:missingSince.Remove($gone); return $false }   # it was a blip: it starts over if it goes again
        if (($now - $script:missingSince[$gone]).TotalSeconds -lt 5) { return $false }
        $script:missingSince.Remove($gone)
        if ($ia) { return (Copy-Side $a $da $ha $ia $b 'new') }
        return (Copy-Side $b $db $hb $ib $a 'new')
    }

    # The user's choice on the dashboard wins - over the saves that were there when it was made. A save made on the
    # other side since is new progress (you chose a save, played it, saved): the choice is done, and it syncs as usual.
    $ca = Test-Chosen $a.path; $cb = Test-Chosen $b.path
    if ($ca -and -not $cb -and $ib -and (Test-NewSinceChoice $a.path $ib $hb $e)) {
        Write-Log "$key : the $($b.label) copy was saved after your choice on the dashboard: that's new progress, the choice is done"
        Clear-Chosen $a.path; $ca = $false
    }
    if ($cb -and -not $ca -and $ia -and (Test-NewSinceChoice $b.path $ia $ha $e)) {
        Write-Log "$key : the $($a.label) copy was saved after your choice on the dashboard: that's new progress, the choice is done"
        Clear-Chosen $b.path; $cb = $false
    }
    if ($ca -and -not $cb) { return (Copy-Side $a $da $ha $ia $b 'chosen') }
    if ($cb -and -not $ca) { return (Copy-Side $b $db $hb $ib $a 'chosen') }
    # A broken copy never replaces a good one, whatever its date or save counter says.
    $badA = Get-SaveProblem $da $db; $badB = Get-SaveProblem $db $da
    if ($badA -and -not $badB) { return (Hold "the $($a.label) copy looks broken ($badA)" "the $($a.label) copy looks broken: $badA") }
    if ($badB -and -not $badA) { return (Hold "the $($b.label) copy looks broken ($badB)" "the $($b.label) copy looks broken: $badB") }
    if ($ProgressOf) { $pa = & $ProgressOf $da; $pb = & $ProgressOf $db }
    # Already held: keep holding (refreshing the record if either side saved again) until the user chooses.
    if (Test-Path -LiteralPath (Get-HeldFile $key)) { return (Hold 'still two different saves') }

    # Saves that carry their own save counter (e.g. Pokemon GBA) say exactly which is newer: a higher counter
    # means a real in-game save; an equal counter is the same progress re-written by an emulator closing
    # (often with a few bytes different), so nothing is copied.
    if ($ProgressOf) {
        if ($null -ne $pa -and $null -ne $pb) {
            if ($pa -eq $pb) {
                # Both at the same save count but past the one they last agreed on: each device saved on its own (both
                # offline), so it's two different games of the same length, not one save re-written - held to choose.
                $bp0 = if ($e) { $e.basep } else { $null }
                if ($null -ne $bp0 -and $pa -ne $bp0) { return (Hold "both sides saved since they last agreed (both at save #$pa)") }
                if (-not $script:state[$key]) { $script:state[$key] = @{ base = $ha; hist = @() }; $script:dirty = $true }
                $script:state[$key].sig = $sig; $script:sigTime[$key] = $now; $script:state[$key].basep = $pa
                return $false
            }
            $bp = if ($e) { $e.basep } else { $null }
            if ($null -ne $bp) {   # which side saved since they last agreed?
                $aN = $pa -ne $bp; $bN = $pb -ne $bp
                if ($aN -and -not $bN) {
                    if ($pa -lt $bp) { Write-Log "$key : $($a.label) went back to save #$pa - rejected"; return (Copy-Side $b $db $hb $ib $a 'stale') }
                    return (Copy-Side $a $da $ha $ia $b 'replaced')
                }
                if ($bN -and -not $aN) {
                    if ($pb -lt $bp) { Write-Log "$key : $($b.label) went back to save #$pb - rejected"; return (Copy-Side $a $da $ha $ia $b 'stale') }
                    return (Copy-Side $b $db $hb $ib $a 'replaced')
                }
                return (Hold "both sides saved since they last agreed (save #$pa and #$pb)")
            }
            if (-not $base) { return (Hold "two different saves met for the first time (save #$pa and #$pb)") }
            # Remembered from before save counters were tracked: the higher counter wins.
            if ($pa -gt $pb) { Write-Log "$key : $($a.label) has save #$pa, $($b.label) has #$pb"; return (Copy-Side $a $da $ha $ia $b "older-save") }
            Write-Log "$key : $($b.label) has save #$pb, $($a.label) has #$pa"
            return (Copy-Side $b $db $hb $ib $a "older-save")
        }
    }

    $aNew = ($ha -ne $base); $bNew = ($hb -ne $base)
    $aStale = $aNew -and ($hist -contains $ha); $bStale = $bNew -and ($hist -contains $hb)

    if ($aNew -and -not $bNew) {
        if ($aStale) { Write-Log "$key : $($a.label) went back to an older save - rejected, restoring the current one"; return (Copy-Side $b $db $hb $ib $a 'stale') }
        return (Copy-Side $a $da $ha $ia $b 'replaced')
    }
    if ($bNew -and -not $aNew) {
        if ($bStale) { Write-Log "$key : $($b.label) went back to an older save - rejected, restoring the current one"; return (Copy-Side $a $da $ha $ia $b 'stale') }
        return (Copy-Side $b $db $hb $ib $a 'replaced')
    }
    # Both differ from the baseline (or there is none yet).
    if ($aStale -and -not $bStale) { return (Copy-Side $b $db $hb $ib $a 'stale') }
    if ($bStale -and -not $aStale) { return (Copy-Side $a $da $ha $ia $b 'stale') }
    if (-not $base) { return (Hold 'two different saves met for the first time') }
    return (Hold 'both sides changed since they last agreed')
}

# ---- one copy of each bridge at a time: two would write the same temporary files and state file over each other. A
# second copy (a restart racing the old one, the task started by hand) waits for the first to let go, or leaves quietly.
if (-not $LockWaitSec) { $LockWaitSec = 30 }
function Lock-Bridge {
    if (-not $BridgeId -or $script:BridgeLock) { return }
    # (the hub's folder is in the name when RcSettings.ps1 is loaded, as every bridge does; else the bridge's alone)
    $name = if (Get-Command Get-RcLockName -ErrorAction SilentlyContinue) { Get-RcLockName $BridgeId } else { "Global\RetroCloud-bridge-$BridgeId" }
    $m = New-Object Threading.Mutex($false, $name)
    $got = $false
    try { $got = $m.WaitOne([TimeSpan]::FromSeconds($LockWaitSec)) }
    catch {   # the last copy ended without letting go (a restart, a crash): it's this one's now
        if ($_.Exception -is [Threading.AbandonedMutexException] -or $_.Exception.InnerException -is [Threading.AbandonedMutexException]) { $got = $true } else { throw }
    }
    # (the process itself ends: "exit" here would only leave this dot-sourced file and the bridge would carry on)
    if (-not $got) { Write-Log "another copy of this bridge is already running: this one stops"; [Environment]::Exit(0) }
    $script:BridgeLock = $m
}
Lock-Bridge
