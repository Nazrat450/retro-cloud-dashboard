# Retro Cloud - where this hub keeps things, for the PowerShell bridges.
#
# Nothing about a particular hub is written into a bridge: every path comes from the dashboard's settings, the same
# ones the dashboard itself reads:
#   dashboard\config.json                 the defaults that ship with Retro Cloud (consoles, folder names, ports)
#   dashboard\data\hub-config.json        this hub's own answers from the setup wizard (where saves and games live...)
# The second is laid over the first: a value in it replaces the default, and a section in both (say "library") is
# merged one level deep. Run from an install (C:\RetroCloud\*.ps1 beside C:\RetroCloud\dashboard) or from a copy of the
# repo (bridges\hub\*.ps1, two folders below dashboard\). RC_DASHBOARD_DIR points somewhere else (the tests do).

$script:RcDashDir = if ($env:RC_DASHBOARD_DIR) { $env:RC_DASHBOARD_DIR } else {
    @((Join-Path $PSScriptRoot 'dashboard'), (Join-Path $PSScriptRoot '..\..\dashboard')) |
        Where-Object { Test-Path (Join-Path $_ 'config.json') } | Select-Object -First 1
}
# The folder a bridge keeps its log and memory in: the install folder (C:\RetroCloud), where the bridge itself is.
$script:RcHubDir = if ($env:RC_HUB_DIR) { $env:RC_HUB_DIR } else { $PSScriptRoot }

function Merge-RcSettings($base, $over) {
    # $over's values replace $base's; an object in both is merged one level down (its own keys replaced).
    if (-not $over) { return $base }
    foreach ($p in $over.PSObject.Properties) {
        $mine = $base.PSObject.Properties[$p.Name]
        if ($mine -and $mine.Value -is [pscustomobject] -and $p.Value -is [pscustomobject]) {
            foreach ($q in $p.Value.PSObject.Properties) { $mine.Value | Add-Member -NotePropertyName $q.Name -NotePropertyValue $q.Value -Force }
        } else {
            $base | Add-Member -NotePropertyName $p.Name -NotePropertyValue $p.Value -Force
        }
    }
    return $base
}

function Get-RcSettings {
    # The merged settings, read once per bridge start (a bridge restarts itself when its script changes, and the
    # wizard restarts the bridges after changing a setting).
    if ($script:RcSettings) { return $script:RcSettings }
    $cfg = [pscustomobject]@{}
    if ($script:RcDashDir) {
        $cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $script:RcDashDir 'config.json') | ConvertFrom-Json
        $hubFile = if ($env:RC_HUB_CONFIG) { $env:RC_HUB_CONFIG } else { Join-Path $script:RcDashDir 'data\hub-config.json' }   # (the tests' made-up hub)
        if (Test-Path $hubFile) { $cfg = Merge-RcSettings $cfg (Get-Content -Raw -Encoding UTF8 $hubFile | ConvertFrom-Json) }
    }
    $script:RcSettings = $cfg
    return $cfg
}

function Get-RcSavesRoot {
    # The folder holding one save folder per console (CloudSaves). Set by the setup wizard.
    $r = (Get-RcSettings).nasRoot
    if (-not $r) { throw 'Retro Cloud has no saves folder yet: run the setup wizard (Setup.bat) first.' }
    return ($r -replace '/', '\')
}

function Get-RcSaveDir([string]$platform) {
    # A console's save folder: <saves folder>\<its "nasFolder" in config.json>, e.g. "DS (melonDS)".
    $p = @((Get-RcSettings).platforms) | Where-Object { $_.id -eq $platform } | Select-Object -First 1
    if (-not $p -or -not $p.nasFolder) { throw "config.json has no save folder name (nasFolder) for '$platform'" }
    return [IO.Path]::Combine((Get-RcSavesRoot), $p.nasFolder)   # (not Join-Path: it wants the drive to exist on this PC)
}

function Get-RcBackupDir([string]$name) {
    # Where replaced saves are kept: <backups folder>\<name> (backupRoot, else <saves folder>\_backups).
    $b = (Get-RcSettings).backupRoot
    $root = if ($b) { $b -replace '/', '\' } else { [IO.Path]::Combine((Get-RcSavesRoot), '_backups') }
    return [IO.Path]::Combine($root, $name)
}

function Get-RcLibraryDir([string]$system) {
    # A console's games in the ROM library: <library root>\<that console's folder>.
    $lib = (Get-RcSettings).library
    $s = @($lib.systems) | Where-Object { $_.id -eq $system } | Select-Object -First 1
    if (-not $lib.root -or -not $s) { return $null }
    # the wizard's "libraryFolders" names each console's folder as this hub's library has it (see hubsettings.py)
    $named = (Get-RcSettings).libraryFolders
    $folder = if ($named -and $named.PSObject.Properties[$system]) { $named.$system } else { $s.folder }
    if (-not $folder) { return $null }
    return [IO.Path]::Combine(($lib.root -replace '/', '\'), $folder)
}

function Get-RcHubDir { $script:RcHubDir }

function Get-RcLockName([string]$id) {
    # The name of a bridge's one-copy lock: the bridge and this hub's folder (a short fingerprint of it), so two hubs on
    # one PC (the setup wizard's --instance) each run their own bridges. Same as hubsettings.lock_name.
    $sha = [Security.Cryptography.SHA1]::Create()
    $full = [IO.Path]::GetFullPath("$script:RcHubDir").TrimEnd('\').ToLowerInvariant()
    $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($full))[0..3] | ForEach-Object { $_.ToString('x2') })
    return "Global\RetroCloud-bridge-$id-$hash"
}

function Get-RcHubFile([string]$name) { [IO.Path]::Combine($script:RcHubDir, $name) }

function Get-RcAdbPhone {
    # The Android phone the hub reaches over ADB (optional): its Syncthing device id and its ADB serial, both chosen in
    # the setup wizard. Empty when there isn't one.
    $phone = (Get-RcSettings).adbPhone
    return [pscustomobject]@{ Syncthing = $(if ($phone) { $phone.device }); Serial = $(if ($phone) { $phone.serial }) }
}

function Get-RcDashboardUrl {
    $port = (Get-RcSettings).port
    if (-not $port) { $port = 8790 }
    return "http://127.0.0.1:$port"
}

function Get-RcStUrl {
    $u = (Get-RcSettings).syncthing.url
    if ($u) { return $u.TrimEnd('/') } else { return 'http://127.0.0.1:8384' }
}

function Get-RcStKey {
    # Syncthing's API key, from its own config.xml (wherever the wizard found Syncthing's settings folder).
    $x = (Get-RcSettings).syncthing.configXml
    if (-not $x) { return $null }   # (not set up yet)
    try { return ([xml](Get-Content $x)).configuration.gui.apikey } catch { return $null }
}
