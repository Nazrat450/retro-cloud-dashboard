# Retro Cloud N64 save bridge (runs on the hub).
#
# The cloud N64 folder holds two emulators' saves for the same games:
#   * PC Project64:  "<name>-<MD5>\<name>.eep|.sra|.fla|_Cont_1.mpk" - one file per save type, in a folder named
#     after the ROM's internal name and the MD5 of the ROM in Project64's byte order. Files are often truncated
#     (Project64 only writes up to the last byte the game touched).
#   * handheld RetroArch: "<rom file name>.srm" - every save type in one 0x48800-byte block:
#     EEPROM 0x0 (0x800), controller paks 0x800 (4 x 0x8000), SRAM 0x20800 (0x8000), FlashRAM 0x28800 (0x20000).
# Same bytes, no byte swapping. Each save type of each game is synced as its own twin through BridgeCore
# (content-aware, stale write-back protection, backups).
#
# Games are matched through the ROM library on the hub, so a new game needs no setup: its ROM file name gives the
# .srm name and its header + MD5 give the Project64 folder. If a ROM is replaced (new version, new MD5), Project64
# starts a fresh folder - the old folder's saves are copied into it so progress carries over.
$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$BridgeId     = 'n64'
$Dir          = (Get-RcSaveDir 'n64')
$RomDir       = (Get-RcLibraryDir 'n64')   # none when the library has no N64 folder: nothing to pair then
$BackupDir    = (Get-RcBackupDir 'N64')
$Log          = (Get-RcHubFile 'N64SaveBridge.log')
$StateFile    = (Get-RcHubFile 'N64SaveBridge.state.json')
$RomCacheFile = (Get-RcHubFile 'N64SaveBridge.roms.json')
$PairsFile    = (Get-RcHubFile 'N64SaveBridge.pairs.json')
$PakTemplate  = (Get-RcHubFile 'N64SaveBridge.mempak.bin')
$DashboardUrl = (Get-RcDashboardUrl)
$SettleMs     = 3000
$FolderId     = 'n64-project64'
$ApiKey       = Get-RcStKey
. (@((Join-Path $PSScriptRoot 'BridgeCore.ps1'), (Join-Path $PSScriptRoot '..\lib\BridgeCore.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)

Add-Type -TypeDefinition @'
using System;
using System.Security.Cryptography;
public static class N64Rom {
    // Return the ROM in big-endian (.z64) order whatever the file's order (.z64 / .v64 / .n64).
    public static byte[] ToZ64(byte[] r) {
        if (r.Length < 4) return r;
        byte[] z = new byte[r.Length];
        if (r[0] == 0x80 && r[1] == 0x37) { Buffer.BlockCopy(r, 0, z, 0, r.Length); }
        else if (r[0] == 0x37 && r[1] == 0x80) { for (int i = 0; i + 1 < r.Length; i += 2) { z[i] = r[i + 1]; z[i + 1] = r[i]; } }
        else if (r[0] == 0x40 && r[1] == 0x12) { for (int i = 0; i + 3 < r.Length; i += 4) { z[i] = r[i + 3]; z[i + 1] = r[i + 2]; z[i + 2] = r[i + 1]; z[i + 3] = r[i]; } }
        else return null;
        return z;
    }
    // Project64 hashes the ROM after swapping it to little-endian 32-bit words.
    public static string Pj64Md5(byte[] z) {
        byte[] n = new byte[z.Length - z.Length % 4];
        for (int i = 0; i < n.Length; i += 4) { n[i] = z[i + 3]; n[i + 1] = z[i + 2]; n[i + 2] = z[i + 1]; n[i + 3] = z[i]; }
        using (var md5 = MD5.Create()) return BitConverter.ToString(md5.ComputeHash(n)).Replace("-", "");
    }
    // Project64's CN64Rom::CleanRomName: header name, trailing spaces/NULs cut, / \ -> -, : -> ;
    public static string CleanName(byte[] z) {
        char[] c = new char[20];
        for (int i = 0; i < 20; i++) c[i] = (char)z[0x20 + i];
        string s = new string(c);
        int nul = s.IndexOf('\0'); if (nul >= 0) s = s.Substring(0, nul);
        s = s.TrimEnd(' ');
        return s.Replace('/', '-').Replace('\\', '-').Replace(':', ';');
    }
    // Index of the last byte that is neither 0x00 nor 0xFF, plus one: the meaningful length of a save.
    public static int DataLength(byte[] b) {
        int n = b.Length; while (n > 0 && (b[n - 1] == 0 || b[n - 1] == 0xFF)) n--; return n;
    }
}
'@

function Scan-Hub {
    if ($ApiKey) { try { Invoke-RestMethod "$(Get-RcStUrl)/rest/db/scan?folder=$FolderId" -Method Post -Headers @{ 'X-API-Key' = $ApiKey } -TimeoutSec 8 | Out-Null } catch {} }
}

# Save types: PJ64 file suffix, offset and size inside the .srm.
$Types = [ordered]@{
    eep = @{ suffix = '.eep';        off = 0x0;     size = 0x800 }
    mpk = @{ suffix = '_Cont_1.mpk'; off = 0x800;   size = 0x8000 }
    sra = @{ suffix = '.sra';        off = 0x20800; size = 0x8000 }
    fla = @{ suffix = '.fla';        off = 0x28800; size = 0x20000 }
}
$SrmSize = 0x48800

$FF = New-Object byte[] 0x20000; for ($i = 0; $i -lt $FF.Length; $i++) { $FF[$i] = 0xFF }
# Presence checks run every pass, so they reuse a file's bytes until its size or time changes. Hashing for
# sync decisions always reads the file fresh (BridgeCore calls 'read').
$script:fileCache = @{}
function Read-Cached($p) {
    $i = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
    if (-not $i) { return ,([byte[]]@()) }
    $k = "$($i.LastWriteTimeUtc.Ticks)|$($i.Length)"; $c = $script:fileCache[$p]
    if (-not $c -or $c.k -ne $k) { $c = @{ k = $k; b = [IO.File]::ReadAllBytes($p) }; $script:fileCache[$p] = $c }
    ,$c.b
}
function Get-Region([byte[]]$srm, $t) { $o = New-Object byte[] $t.size; [Array]::Copy($srm, $t.off, $o, 0, $t.size); ,$o }
# Does this block hold a save of the given type? Blank EEPROM/FlashRAM is all 0xFF, blank SRAM 0x00 or 0xFF,
# and a controller pak counts only when its note table (16 x 32 bytes at 0x300) lists at least one game save.
function Test-HasData([byte[]]$b, $type) {
    if (-not $b -or $b.Length -eq 0) { return $false }
    if ($type -eq 'mpk') {
        if ($b.Length -lt 0x500) { return $false }
        # A real note has a game code and a start page in the data area (5..127). An empty pak formatted by
        # RetroArch is filled with 00 03 00 03..., which looks like a game code but never like a start page.
        for ($i = 0; $i -lt 16; $i++) {
            $o = 0x300 + $i * 0x20; $start = ([int]$b[$o + 6] -shl 8) -bor $b[$o + 7]
            if (($b[$o] -or $b[$o + 1] -or $b[$o + 2] -or $b[$o + 3]) -and $start -ge 5 -and $start -le 127) { return $true }
        }
        return $false
    }
    return [N64Rom]::DataLength($b) -gt 0
}
# Compare saves by their meaningful bytes only: Project64 truncates files, RetroArch pads with 0x00/0xFF.
$NormHash = { param([byte[]]$b) $n = [N64Rom]::DataLength($b); $c = New-Object byte[] $n; [Array]::Copy($b, $c, $n); Get-Hash $c }

function New-SrmImage {
    $img = New-Object byte[] $SrmSize
    for ($o = 0; $o -lt $SrmSize; $o += $FF.Length) { [Array]::Copy($FF, 0, $img, $o, [Math]::Min($FF.Length, $SrmSize - $o)) }
    if (Test-Path $PakTemplate) {
        $pak = [IO.File]::ReadAllBytes($PakTemplate)
        if ($pak.Length -eq 0x8000) { for ($p = 0; $p -lt 4; $p++) { [Array]::Copy($pak, 0, $img, 0x800 + $p * 0x8000, 0x8000) } }
    }
    ,$img
}
# Keep an empty, formatted controller pak from a RetroArch .srm (pack 4 is never used) for new .srm files.
function Save-PakTemplate($srmPath) {
    if (Test-Path $PakTemplate) { return }
    try {
        $b = [IO.File]::ReadAllBytes($srmPath)
        if ($b.Length -ne $SrmSize) { return }
        $pak = New-Object byte[] 0x8000; [Array]::Copy($b, 0x18800, $pak, 0, 0x8000)
        if (-not (Test-HasData $pak 'mpk') -and [N64Rom]::DataLength($pak) -gt 0) { [IO.File]::WriteAllBytes($PakTemplate, $pak); Write-Log "saved an empty controller pak template from $(Split-Path $srmPath -Leaf)" }
    } catch {}
}

# ---- ROM library index: file -> internal name (+ Project64 MD5, computed only when a save needs it)
$RomCache = @{}
if (Test-Path $RomCacheFile) { try { (Get-Content $RomCacheFile -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $RomCache[$_.Name] = $_.Value } } catch {} }
$script:romsListed = [DateTime]::MinValue; $script:roms = @(); $script:romCacheDirty = $false
function Update-RomIndex {
    if (([DateTime]::UtcNow - $script:romsListed).TotalSeconds -lt 120) { return }
    $script:romsListed = [DateTime]::UtcNow
    $list = @(Get-ChildItem -LiteralPath $RomDir -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in '.z64', '.n64', '.v64' })
    if (-not $list) { return }   # NAS not reachable right now - keep the previous index
    $out = @()
    foreach ($f in $list) {
        $sig = "$($f.Length)|$($f.LastWriteTimeUtc.Ticks)"
        $c = $RomCache[$f.Name]
        if (-not $c -or $c.sig -ne $sig) {
            try {
                $fs = [IO.File]::OpenRead($f.FullName); $h = New-Object byte[] 0x40; [void]$fs.Read($h, 0, 0x40); $fs.Close()
                $z = [N64Rom]::ToZ64($h)
                $c = [pscustomobject]@{ sig = $sig; name = $(if ($z) { [N64Rom]::CleanName($z) } else { '' }); md5 = $null }
            } catch { continue }
            $RomCache[$f.Name] = $c; $script:romCacheDirty = $true
        }
        if ($c.name) { $out += [pscustomobject]@{ file = $f.Name; path = $f.FullName; base = $f.BaseName; name = $c.name } }
    }
    $script:roms = $out
}
function Get-RomMd5($rom) {
    $c = $RomCache[$rom.file]
    if (-not $c.md5) {
        try { $z = [N64Rom]::ToZ64([IO.File]::ReadAllBytes($rom.path)) }
        catch { Warn-Once "can't read the ROM '$($rom.file)' just now ($($_.Exception.Message)): its saves wait for it"; return $null }   # that game only, this pass
        $c.md5 = [N64Rom]::Pj64Md5($z); $script:romCacheDirty = $true
    }
    $c.md5
}

# ---- one save type of one game as a twin pair. The scriptblocks run inside BridgeCore's Sync-Twins and see the
# main loop's $type through PowerShell's dynamic scoping (no closures: they would hide this script's functions).
function New-PjSide($pjDir, $name, $type) {
    $t = $Types[$type]
    @{  label = "PC $($t.suffix)"; canWrite = $true; path = Join-Path $pjDir "$name$($t.suffix)"; hash = $NormHash
        present = { param($p) Test-HasData (Read-Cached $p) $type }
        read  = { param($p) ,[IO.File]::ReadAllBytes($p) }
        write = { param([byte[]]$data, $p, $stamp)
                  New-Item -ItemType Directory -Force (Split-Path $p -Parent) | Out-Null
                  Write-Bytes $data $p $stamp } }
}
function New-SrmSide($srmPath, $type) {
    $t = $Types[$type]
    @{  label = "handheld .srm ($type)"; canWrite = $true; path = $srmPath; hash = $NormHash
        present = { param($p) $b = Read-Cached $p; ($b.Length -eq $SrmSize) -and (Test-HasData (Get-Region $b $Types[$type]) $type) }
        read  = { param($p) ,(Get-Region ([IO.File]::ReadAllBytes($p)) $Types[$type]) }
        write = { param([byte[]]$data, $p, $stamp)
                  $t = $Types[$type]
                  $img = if (Test-Path -LiteralPath $p) { [IO.File]::ReadAllBytes($p) } else { New-SrmImage }
                  if ($img.Length -ne $SrmSize) { $img = New-SrmImage }
                  [Array]::Copy($FF, 0, $img, $t.off, $t.size)   # the part the data doesn't reach stays blank
                  [Array]::Copy($data, 0, $img, $t.off, [Math]::Min($data.Length, $t.size))
                  Write-Bytes $img $p $stamp } }
}

$state = Load-State; $sigTime = @{}; $script:warned = @()
function Warn-Once($msg) { if ($script:warned -notcontains $msg) { Write-Log $msg; $script:warned += $msg } }
Write-Log "N64 bridge started (per save type, content-aware, stale write-back protection)"
while ($true) {
    Restart-IfUpdated $PSCommandPath
    try {
        Send-Heartbeat "watching $(@($state.Keys).Count) N64 saves"
        $map = [ordered]@{}
        if ($RomDir -and (Test-Path -LiteralPath $RomDir)) { Update-RomIndex }
        foreach ($sp in Get-Spaces) {   # the admin's saves, then each other person's (the ROM library is shared)
          Use-Space $sp
          if ((Test-Path -LiteralPath $Dir) -and ($RomDir -and (Test-Path -LiteralPath $RomDir))) {
            $dirty = $false; $wrote = $false
            $entries = @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch '^\.st|sync-conflict|bridge-tmp|restore-tmp|~syncthing~' })
            $srmNames = @($entries | Where-Object { -not $_.PSIsContainer -and $_.Extension -eq '.srm' } | ForEach-Object { $_.BaseName })
            $pjDirs = @($entries | Where-Object { $_.PSIsContainer -and $_.Name -match '^(.+)-([0-9A-F]{32})$' })
            $pjNames = @($pjDirs | ForEach-Object { $_.Name -replace '-[0-9A-F]{32}$', '' })

            # Games that have a save on either side.
            $cands = @($script:roms | Where-Object { $srmNames -contains $_.base -or $pjNames -contains $_.name })
            foreach ($s in $srmNames) { if (-not ($script:roms | Where-Object { $_.base -eq $s })) { Warn-Once "no ROM named '$s' in the library - its .srm is left alone" } }

            # Several ROM files with the same contents share one Project64 folder: pair it with one of them only.
            $pairs = @{}
            foreach ($g in (@($cands | Where-Object { Get-RomMd5 $_ }) | Group-Object { Get-RomMd5 $_ })) {
                $pick = @($g.Group | Sort-Object @{ e = { if (Test-Path -LiteralPath (Join-Path $Dir "$($_.base).srm")) { (Get-Item -LiteralPath (Join-Path $Dir "$($_.base).srm") -Force).LastWriteTimeUtc } else { [DateTime]::MinValue } }; Descending = $true }, base)[0]
                if ($g.Count -gt 1) { Warn-Once "identical ROM files $(($g.Group | ForEach-Object { "'$($_.file)'" }) -join ', ') - syncing '$($pick.file)' only" }
                $pairs[$pick.base] = [pscustomobject]@{ rom = $pick; md5 = $g.Name; pjDir = Join-Path $Dir "$($pick.name)-$($g.Name)" }
            }

            foreach ($base in ($pairs.Keys | Sort-Object)) {
              try {   # a game that can't be read is logged and left for the next pass; the others carry on
                $p = $pairs[$base]; $name = $p.rom.name; $srm = Join-Path $Dir "$base.srm"
                $map["$($sp.prefix)$name-$($p.md5)"] = $base   # each person's own pick: "<id>|" before theirs
                # ROM replaced by a new version: Project64 will look in a new folder - carry the newest old one over.
                if (-not (Test-Path -LiteralPath $p.pjDir)) {
                    $same = @($script:roms | Where-Object { $_.name -eq $name })
                    $old = @($pjDirs | Where-Object { $_.Name -like "$name-*" } | Sort-Object LastWriteTimeUtc -Descending)
                    if ($same.Count -eq 1 -and $old) {
                        New-Item -ItemType Directory -Force $p.pjDir | Out-Null
                        foreach ($f in (Get-ChildItem -LiteralPath $old[0].FullName -File -Force)) { Copy-Item -LiteralPath $f.FullName (Join-Path $p.pjDir $f.Name); (Get-Item -LiteralPath (Join-Path $p.pjDir $f.Name) -Force).LastWriteTimeUtc = $f.LastWriteTimeUtc }
                        Write-Log "$base : ROM changed - copied PC saves from $($old[0].Name) to $(Split-Path $p.pjDir -Leaf)"
                        $wrote = $true
                    }
                }
                if ((Test-Path -LiteralPath $srm) -and -not $sp.prefix) { Save-PakTemplate $srm }   # only ever from the admin's own saves
                foreach ($type in $Types.Keys) {
                    if (Sync-Twins "$($sp.prefix)$base|$type" (New-PjSide $p.pjDir $name $type) (New-SrmSide $srm $type)) { $wrote = $true }
                }
              } catch { Write-Log "$base : couldn't be synced this pass ($($_.Exception.Message)): tried again next pass" }
            }
            if ($wrote -or $dirty -or $script:dirty) { Save-State $state; $script:dirty = $false }
            if ($wrote) { Start-Sleep -Milliseconds 1500; Scan-Hub }
          }
        }
        Use-Space $script:HomeSpace
        if ((Test-Path -LiteralPath $Dir) -and ($RomDir -and (Test-Path -LiteralPath $RomDir))) {   # as before: never cleared while the hub is away
            # For the dashboard: which Project64 folder belongs to which ROM (.srm) name (the same for everyone: it comes from the ROMs).
            $json = $map | ConvertTo-Json -Compress
            if (-not (Test-Path $PairsFile) -or [IO.File]::ReadAllText($PairsFile) -ne $json) { Write-FileSafe $PairsFile $json }   # no BOM: read by Python
        }
        if ($script:romCacheDirty) { Write-FileSafe $RomCacheFile ($RomCache | ConvertTo-Json -Depth 3) -Bom; $script:romCacheDirty = $false }
    } catch { Write-Log "error: $_" }
    Start-Sleep -Seconds 5
}
