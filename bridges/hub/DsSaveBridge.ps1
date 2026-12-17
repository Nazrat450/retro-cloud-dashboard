# Retro Cloud DS save bridge (runs on the hub).
# The Knulli handheld runs DS games in Advanced DraStic, which keeps saves as "<rom>.dsv" in
# advanced_drastic\saves inside the cloud DS folder. A .dsv is the raw battery save plus a 122-byte
# DeSmuME footer. melonDS uses the raw "<rom>.sav" at the folder root, and RetroArch's melonDS DS core the same raw
# save as "<rom>.srm" beside it: each .sav is kept in step with its .dsv and its .srm twin.
# Pairing rules (content-aware, stale write-back protection, backups) live in ..\lib\BridgeCore.ps1.
$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$BridgeId     = 'ds'
$SavDir       = (Get-RcSaveDir 'nds')
$DsvDir       = Join-Path $SavDir 'advanced_drastic\saves'
$BackupDir    = (Get-RcBackupDir 'DS')
$Log          = (Get-RcHubFile 'DsSaveBridge.log')
$StateFile    = (Get-RcHubFile 'DsSaveBridge.state.json')
$DashboardUrl = (Get-RcDashboardUrl)
$SettleMs     = 3000
$FolderId     = 'ds-melonds'
$ApiKey       = Get-RcStKey
$SpaceDirs    = @('SavDir', 'DsvDir')   # both move to each person's own DS folder
. (@((Join-Path $PSScriptRoot 'BridgeCore.ps1'), (Join-Path $PSScriptRoot '..\lib\BridgeCore.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)

$Cookie = [Text.Encoding]::ASCII.GetBytes('|-DESMUME SAVE-|')
$Snip   = [Text.Encoding]::ASCII.GetBytes('|<--Snip above here to create a raw sav by excluding this DeSmuME savedata footer:')

function Test-Footer([byte[]]$b) {
    if ($b.Length -lt 122) { return $false }
    for ($i = 0; $i -lt 16; $i++) { if ($b[$b.Length - 16 + $i] -ne $Cookie[$i]) { return $false } }
    return $true
}
function New-Footer([int]$size) {
    $addr = if ($size -le 512) { 1 } elseif ($size -le 65536) { 2 } else { 3 }
    $ms = New-Object IO.MemoryStream; $w = New-Object IO.BinaryWriter($ms)
    $w.Write($Snip); $w.Write([int]$size); $w.Write([int]$size); $w.Write([int]0)
    $w.Write([int]$addr); $w.Write([int]$size); $w.Write([int]0); $w.Write($Cookie)
    $w.Flush(); return ,$ms.ToArray()
}
function Scan-Hub {
    if ($ApiKey) { try { Invoke-RestMethod "$(Get-RcStUrl)/rest/db/scan?folder=$FolderId" -Method Post -Headers @{ 'X-API-Key' = $ApiKey } -TimeoutSec 8 | Out-Null } catch {} }
}

$SavSide = @{
    label = 'melonDS .sav'; canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes $data $p $stamp }
}
$SrmSide = @{
    label = 'RetroArch .srm'; canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes $data $p $stamp }
}
$DsvSide = @{
    label = 'handheld .dsv'; canWrite = $true
    read  = { param($p) [byte[]]$b = [IO.File]::ReadAllBytes($p)
              if (-not (Test-Footer $b)) { return ,$b }
              $d = New-Object byte[] ($b.Length - 122); [Array]::Copy($b, $d, $d.Length); return ,$d }
    write = { param([byte[]]$data, $p, $stamp)
              [byte[]]$footer = New-Footer $data.Length
              if (Test-Path -LiteralPath $p) {
                  [byte[]]$old = [IO.File]::ReadAllBytes($p)
                  # Keep DraStic's own footer when the save size hasn't changed.
                  if ((Test-Footer $old) -and ($old.Length - 122) -eq $data.Length) { [byte[]]$footer = $old[($old.Length - 122)..($old.Length - 1)] }
              }
              $out = New-Object byte[] ($data.Length + $footer.Length)
              [Array]::Copy($data, $out, $data.Length); [Array]::Copy($footer, 0, $out, $data.Length, $footer.Length)
              Write-Bytes $out $p $stamp }
}

$state = Load-State; $sigTime = @{}
Write-Log "DS bridge started (content-aware, stale write-back protection)"
while ($true) {
    Restart-IfUpdated $PSCommandPath
    try {
        Send-Heartbeat "watching $(@($state.Keys).Count) DS saves"
        foreach ($sp in Get-Spaces) {   # the admin's saves, then each other person's
            Use-Space $sp
            if (-not (Test-Path -LiteralPath $SavDir)) { continue }
            $drastic = Test-Path -LiteralPath $DsvDir   # .dsv twins only for someone whose folder has DraStic's saves folder
            $dirty = $false; $wrote = $false
            $names = @(Get-ChildItem -LiteralPath $SavDir -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in '.sav', '.srm' }) +
                     @(Get-ChildItem -LiteralPath $DsvDir -Filter *.dsv -File -Force -ErrorAction SilentlyContinue) |
                     Where-Object { $_.Name -notmatch 'sync-conflict|bridge-tmp|restore-tmp' } | ForEach-Object { $_.BaseName } | Sort-Object -Unique
            foreach ($n in $names) {
                $s = $SavSide.Clone(); $s.path = Join-Path $SavDir "$n.sav"
                $d = $DsvSide.Clone(); $d.path = Join-Path $DsvDir "$n.dsv"
                $r = $SrmSide.Clone(); $r.path = Join-Path $SavDir "$n.srm"
                # the .sav is the middle one: a save made in any of the three reaches the other two (the .srm pair has
                # its own key, so the .sav/.dsv pairs' state from before stays as it was)
                if (Sync-Twins "$($sp.prefix)$n|srm" $s $r) { $wrote = $true }
                if ($drastic -and (Sync-Twins "$($sp.prefix)$n" $s $d)) { $wrote = $true }
            }
            if ($wrote -or $dirty) { Save-State $state }
            if ($wrote) { Start-Sleep -Milliseconds 1500; Scan-Hub }   # let the SMB write flush, then nudge the hub to index+push
        }
        Use-Space $script:HomeSpace
    } catch { Write-Log "error: $_" }
    Start-Sleep -Seconds 5
}
