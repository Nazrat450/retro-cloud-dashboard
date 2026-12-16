# Retro Cloud GBC save bridge (runs on the hub).
# The cloud GBC folder holds both VBA-M "<rom>.sav" (from the PC) and Gambatte "<rom>.srm" (from the handheld),
# which are the same raw battery data under different names. Keep each .sav and its .srm twin identical.
# Pairing rules (content-aware, stale write-back protection, backups) live in BridgeCore.ps1.
$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$BridgeId     = 'gbc'
$Dir          = (Get-RcSaveDir 'gbc')
$BackupDir    = (Get-RcBackupDir 'GBC')
$Log          = (Get-RcHubFile 'GbcSaveBridge.log')
$StateFile    = (Get-RcHubFile 'GbcSaveBridge.state.json')
$DashboardUrl = (Get-RcDashboardUrl)
$SettleMs     = 3000
$FolderId     = 'gbc-vbam'
$ApiKey       = Get-RcStKey
. (@((Join-Path $PSScriptRoot 'BridgeCore.ps1'), (Join-Path $PSScriptRoot '..\lib\BridgeCore.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)

function Scan-Hub {
    if ($ApiKey) { try { Invoke-RestMethod "$(Get-RcStUrl)/rest/db/scan?folder=$FolderId" -Method Post -Headers @{ 'X-API-Key' = $ApiKey } -TimeoutSec 8 | Out-Null } catch {} }
}
$Raw = @{
    canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes $data $p $stamp }
}

$state = Load-State; $sigTime = @{}
Write-Log "GBC bridge started (content-aware, stale write-back protection)"
while ($true) {
    Restart-IfUpdated $PSCommandPath
    try {
        Send-Heartbeat "watching $(@($state.Keys).Count) GBC saves"
        foreach ($sp in Get-Spaces) {   # the admin's saves, then each other person's
            Use-Space $sp
            if (-not (Test-Path -LiteralPath $Dir)) { continue }
            $dirty = $false; $wrote = $false
            $names = Get-ChildItem -LiteralPath $Dir -File -Force -ErrorAction SilentlyContinue |
                     Where-Object { $_.Extension -in '.sav', '.srm' -and $_.Name -notmatch 'sync-conflict|bridge-tmp|restore-tmp' } |
                     ForEach-Object { $_.BaseName } | Sort-Object -Unique
            foreach ($n in $names) {
                # compared on the battery RAM alone: a VBA-M/mGBA .sav keeps its clock, the .srm gets just the RAM
                $s = $GbSav.Clone(); $s.label = 'PC .sav'; $s.path = Join-Path $Dir "$n.sav"
                $r = $GbSrm.Clone(); $r.label = 'handheld .srm'; $r.path = Join-Path $Dir "$n.srm"
                if (Sync-Twins "$($sp.prefix)$n" $s $r) { $wrote = $true }
            }
            if ($wrote -or $dirty) { Save-State $state }
            if ($wrote) { Start-Sleep -Milliseconds 1500; Scan-Hub }
        }
        Use-Space $script:HomeSpace
    } catch { Write-Log "error: $_" }
    Start-Sleep -Seconds 5
}
