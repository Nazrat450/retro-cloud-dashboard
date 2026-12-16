# Retro Cloud PS1 memory-card bridge (runs on the hub).
#
# The cloud PS1 folder holds the PC's DuckStation cards "<title> (region)_N.mcd" and the handheld's RetroArch
# cards "<rom>.srm". Same 128 KB "MC" card, different names, paired by normalized title (strip [serial],
# (region) and _N). Pairing rules (content-aware, stale write-back protection, backups) live in BridgeCore.ps1.
#   * A title with >1 .mcd or >1 .srm (e.g. a stray doubled-name file) -> SKIP + log. Never pick arbitrarily.
#     Except: DuckStation's own card beside one this bridge made earlier ("<srm base>_1.mcd", which DuckStation never
#     opens when it names cards by title): the bridge-made one is retired to the backups if it holds nothing else.
#   * only .srm (no card yet) -> create "<srm base>_1.mcd" (exact base + _1, no region doubling).
#   * only .mcd               -> the handheld's "<rom>.srm" is made from it when exactly one game in the PS1 ROM
#     library has the same title (handhelds download the games under those names), so PC progress reaches them.
#   * A freshly formatted card with no saves on it (RetroArch and DuckStation make one at first boot) counts as no save,
#     so the side with saves fills it (backed up first) instead of the pair being held as a conflict.
$ErrorActionPreference = 'Continue'
. (@((Join-Path $PSScriptRoot 'RcSettings.ps1'), (Join-Path $PSScriptRoot '..\lib\RcSettings.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)   # where this hub keeps things
$BridgeId     = 'ps1'
$Dir          = (Get-RcSaveDir 'ps1')
$BackupDir    = (Get-RcBackupDir 'PS1')
$Log          = (Get-RcHubFile 'Ps1SaveBridge.log')
$StateFile    = (Get-RcHubFile 'Ps1SaveBridge.state.json')
$DashboardUrl = (Get-RcDashboardUrl)
$SettleMs     = 3000
$FolderId     = 'ps1-duckstation'
$RomLib       = (Get-RcLibraryDir 'ps1')
$ApiKey       = Get-RcStKey
. (@((Join-Path $PSScriptRoot 'BridgeCore.ps1'), (Join-Path $PSScriptRoot '..\lib\BridgeCore.ps1')) | Where-Object { Test-Path $_ } | Select-Object -First 1)

function Scan-Hub {
    if ($ApiKey) { try { Invoke-RestMethod "$(Get-RcStUrl)/rest/db/scan?folder=$FolderId" -Method Post -Headers @{ 'X-API-Key' = $ApiKey } -TimeoutSec 8 | Out-Null } catch {} }
}
function Get-Norm($base) { $n = $base -replace '\[[^\]]*\]', '' -replace '\([^)]*\)', '' -replace '_\d+$', ''; ($n -replace '\s+', ' ').Trim().ToLower() }
$Raw = @{
    canWrite = $true
    read  = { param($p) return ,[IO.File]::ReadAllBytes($p) }
    write = { param([byte[]]$data, $p, $stamp) Write-Bytes $data $p $stamp }
    # a card with every directory frame free (0xA0) has no saves on it: freshly formatted, it counts as absent
    present = { param($p) $d = [IO.File]::ReadAllBytes($p)
        if ($d.Length -lt 0x800 -or $d[0] -ne 0x4D -or $d[1] -ne 0x43) { return $true }
        for ($i = 1; $i -le 15; $i++) { if ($d[$i * 128] -ne 0xA0) { return $true } }
        return $false }
}
# The PS1 library's games by title (normalised the same way): which .srm name a handheld uses for a title.
$script:romTitles = $null; $script:romAt = [DateTime]::MinValue
function Get-RomFor($norm) {
    if (-not $script:romTitles -or ([DateTime]::UtcNow - $script:romAt).TotalMinutes -gt 10) {
        $script:romAt = [DateTime]::UtcNow; $t = @{}
        Get-ChildItem -LiteralPath $RomLib -File -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in '.cue', '.chd', '.pbp', '.m3u', '.iso' -and $_.FullName -notmatch '\\_' } |
            ForEach-Object { $k = Get-Norm $_.BaseName; if (-not $t[$k]) { $t[$k] = @() }; $t[$k] += $_.BaseName }
        $script:romTitles = $t
    }
    $hit = @($script:romTitles[$norm] | Sort-Object -Unique)
    if ($hit.Count -eq 1) { return $hit[0] }
    return $null   # none, or several (discs, versions): never guess
}

$state = Load-State; $sigTime = @{}
Write-Log "PS1 bridge started (content-aware, stale write-back protection)"
while ($true) {
    Restart-IfUpdated $PSCommandPath
    try {
        Send-Heartbeat "watching $(@($state.Keys).Count) PS1 cards"
        foreach ($sp in Get-Spaces) {   # the admin's saves, then each other person's
            Use-Space $sp
            if (-not (Test-Path -LiteralPath $Dir)) { continue }
            $dirty = $false; $wrote = $false
            $files = Get-ChildItem -LiteralPath $Dir -File -Force -ErrorAction SilentlyContinue |
                     Where-Object { $_.Extension -in '.mcd', '.srm' -and $_.Name -notmatch 'sync-conflict|bridge-tmp|restore-tmp|~syncthing~' }
            foreach ($g in ($files | Group-Object { Get-Norm $_.BaseName })) {
              try {   # a card that can't be read is logged and left for the next pass; the others carry on
                $mcds = @($g.Group | Where-Object Extension -eq '.mcd')
                $srms = @($g.Group | Where-Object Extension -eq '.srm')
                if ($mcds.Count -eq 2 -and $srms.Count -eq 1) {
                    # DuckStation's card beside the one this bridge once made for the .srm ("<srm base>_1.mcd"): pair with
                    # DuckStation's, and retire ours if it holds nothing the other two don't (never anything else)
                    $ours = @($mcds | Where-Object { $_.BaseName -eq "$($srms[0].BaseName)_1" })
                    if ($ours.Count -eq 1) {
                        $theirs = @($mcds | Where-Object { $_.FullName -ne $ours[0].FullName })[0]
                        $ho = Get-Hash ([IO.File]::ReadAllBytes($ours[0].FullName))
                        $same = @((Get-Hash ([IO.File]::ReadAllBytes($theirs.FullName))), (Get-Hash ([IO.File]::ReadAllBytes($srms[0].FullName))))
                        if (($same -contains $ho -or -not (& $Raw.present $ours[0].FullName)) -and (Backup-File $ours[0].FullName 'retired')) {
                            Remove-Item -LiteralPath $ours[0].FullName -Force -ErrorAction Stop
                            Write-Log "$($g.Name) : the card this bridge made ($($ours[0].Name)) retired: DuckStation's own card is $($theirs.Name)"
                            $mcds = @($theirs); $wrote = $true
                        }
                    }
                }
                if ($mcds.Count -gt 1 -or $srms.Count -gt 1) {
                    if ($script:warned -notcontains $g.Name) { Write-Log "SKIP '$($g.Name)': ambiguous ($($mcds.Count) mcd / $($srms.Count) srm) - resolve stray files"; $script:warned += $g.Name }
                    continue
                }
                if (-not $srms) {   # only a PC card: the handheld's .srm is made from it, named after the library's game
                    $rom = Get-RomFor $g.Name
                    if (-not $rom -or -not (& $Raw.present $mcds[0].FullName)) { continue }
                    $srmPath = Join-Path $Dir "$rom.srm"
                } else { $srmPath = $srms[0].FullName }
                $m = $Raw.Clone(); $m.label = 'PC .mcd'; $m.path = if ($mcds) { $mcds[0].FullName } else { Join-Path $Dir "$($srms[0].BaseName)_1.mcd" }
                $r = $Raw.Clone(); $r.label = 'handheld .srm'; $r.path = $srmPath
                if (Sync-Twins "$($sp.prefix)$($g.Name)" $m $r) { $wrote = $true }
              } catch { Write-Log "$($g.Name) : couldn't be synced this pass ($($_.Exception.Message)): tried again next pass" }
            }
            if ($wrote -or $dirty) { Save-State $state }
            if ($wrote) { Start-Sleep -Milliseconds 1500; Scan-Hub }
        }
        Use-Space $script:HomeSpace
    } catch { Write-Log "error: $_" }
    Start-Sleep -Seconds 5
}
