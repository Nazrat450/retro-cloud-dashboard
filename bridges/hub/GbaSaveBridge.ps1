# Retro Cloud GBA save bridge (runs on the hub).
# The cloud GBA folder holds VBA-M "<rom>.sav" (synced from your PC's ROM folder) and RetroArch
# "<rom>.srm" (from the handheld and the phone) - the same raw battery data under different names.
# Keep each .sav and its .srm twin identical.
# Pairing rules (content-aware, stale write-back protection, backups) live in BridgeCore.ps1.
$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$BridgeId     = 'gba'
$Dir          = (Get-RcSaveDir 'gba')
$BackupDir    = (Get-RcBackupDir 'GBA')
$Log          = (Get-RcHubFile 'GbaSaveBridge.log')
$StateFile    = (Get-RcHubFile 'GbaSaveBridge.state.json')
$DashboardUrl = (Get-RcDashboardUrl)
$SettleMs     = 3000
$FolderId     = 'gba-mgba'
$ApiKey       = Get-RcStKey
. (@((Join-Path $PSScriptRoot 'BridgeCore.ps1'), (Join-Path $PSScriptRoot '..\lib\BridgeCore.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)

function Scan-Hub {
    if ($ApiKey) { try { Invoke-RestMethod "$(Get-RcStUrl)/rest/db/scan?folder=$FolderId" -Method Post -Headers @{ 'X-API-Key' = $ApiKey } -TimeoutSec 8 | Out-Null } catch {} }
}
# Pokemon GBA (gen 3, incl. hacks like Radical Red) saves: every 4 KB sector ends with the signature
# 0x08012025 and a save counter that goes up by one each time you save in-game. Other games: $null.
$ProgressOf = {
    param([byte[]]$b)
    if ($b.Length -lt 0x1C000) { return $null }
    $max = -1; $found = 0
    for ($o = 0; $o + 0x1000 -le [Math]::Min($b.Length, 0x1C000); $o += 0x1000) {
        if ([BitConverter]::ToUInt32($b, $o + 0xFF8) -eq 0x08012025) { $found++; $max = [Math]::Max($max, [BitConverter]::ToUInt32($b, $o + 0xFFC)) }
    }
    if ($found -ge 14) { return [long]$max } else { return $null }
}
$Raw = @{
    canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes $data $p $stamp }
}

$state = Load-State; $sigTime = @{}
Write-Log "GBA bridge started (content-aware, stale write-back protection)"
while ($true) {
    Restart-IfUpdated $PSCommandPath
    try {
        Send-Heartbeat "watching $(@($state.Keys).Count) GBA saves"
        foreach ($sp in Get-Spaces) {   # the admin's saves, then each other person's
            Use-Space $sp
            if (-not (Test-Path -LiteralPath $Dir)) { continue }
            $dirty = $false; $wrote = $false
            $names = Get-ChildItem -LiteralPath $Dir -File -Force -ErrorAction SilentlyContinue |
                     Where-Object { $_.Extension -in '.sav', '.srm' -and $_.Name -notmatch 'sync-conflict|bridge-tmp|restore-tmp' } |
                     ForEach-Object { $_.BaseName } | Sort-Object -Unique
            foreach ($n in $names) {
                $s = $Raw.Clone(); $s.label = 'PC .sav'; $s.path = Join-Path $Dir "$n.sav"
                $r = $Raw.Clone(); $r.label = 'RetroArch .srm'; $r.path = Join-Path $Dir "$n.srm"
                if (Sync-Twins "$($sp.prefix)$n" $s $r) { $wrote = $true }
            }
            if ($wrote -or $dirty) { Save-State $state }
            if ($wrote) { Start-Sleep -Milliseconds 1500; Scan-Hub }
        }
        Use-Space $script:HomeSpace
    } catch { Write-Log "error: $_" }
    Start-Sleep -Seconds 5
}
