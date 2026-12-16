# Install / update Retro Cloud on the hub (the always-on Windows PC that keeps everyone's saves in step).
#
#   powershell -ExecutionPolicy Bypass -File install\install-hub.ps1 [-Target C:\RetroCloud] [-Port 8790] [-NetworkSaves] [-Reboot]
#
# Normally the setup wizard (Setup.bat in the repo's root) runs this for you, after it has asked where your saves and
# games are. Run it again by itself to update an installed hub from a newer copy of the repo: it never touches the
# hub's own settings and records (dashboard\data), only the program files.
#
# Run it elevated (for the firewall rules and the network-share setting), as the account that signs in on the hub: the
# dashboard and bridges run in that account's session, so they can reach a network share it has saved credentials for.
# It:
#   1. copies the dashboard, the bridges, the Toolbox scripts and the tools into $Target (keeps dashboard\data),
#   2. registers each one as a logon task that never times out and restarts itself if it stops,
#   3. opens the dashboard port (and the 3DS check-in port) to the local network only,
#   4. with -NetworkSaves (saves or games on a NAS / network share): turns off the SMB client's metadata caches, which
#      can serve stale timestamps and fool the bridges,
#   5. starts everything, or restarts the PC with -Reboot.
# Safe to re-run: running bridges notice their new script and restart themselves.
param(
    [string]$Target = 'C:\RetroCloud',
    [string]$User   = $env:USERNAME,
    [int]$Port      = 8790,
    [switch]$NetworkSaves,
    [switch]$NoStart,
    [switch]$Reboot
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path $PSScriptRoot

"== Copying files to $Target"
New-Item -ItemType Directory -Force $Target, "$Target\dashboard\static", "$Target\dashboard\data", "$Target\tools" | Out-Null
Copy-Item "$Repo\bridges\lib\*.ps1", "$Repo\bridges\lib\*.py" $Target -Force       # BridgeCore, RcSettings, the 3DS link
Copy-Item "$Repo\bridges\hub\*.ps1", "$Repo\bridges\hub\*.py" $Target -Force       # every bridge
Copy-Item "$Repo\dashboard\*.py", "$Repo\dashboard\*.json" "$Target\dashboard" -Force   # every module, and the default settings
foreach ($d in 'romdb', 'pc') {
    New-Item -ItemType Directory -Force "$Target\dashboard\$d" | Out-Null
    Copy-Item "$Repo\dashboard\$d\*" "$Target\dashboard\$d" -Recurse -Force   # official names and checksums; the PC helpers
}
Copy-Item "$Repo\dashboard\static\*" "$Target\dashboard\static" -Recurse -Force
Copy-Item "$Repo\tools\people.py" "$Target\tools" -Force   # make or fix an account from the hub itself
# The Toolbox scripts the dashboard runs itself (the RetroAchievements sign-in, over SSH) are looked for here
New-Item -ItemType Directory -Force "$Target\toolbox" | Out-Null
Copy-Item "$Repo\toolbox\*" "$Target\toolbox" -Force

# RetroAchievements' own hashing tool, for disc games (PS1/PS2/PSP/GameCube/Wii): from its official release. Without it
# those games are matched by name until it's there (cartridges are hashed by the dashboard itself).
$raHasher = "$Target\tools\ra\RAHasher.exe"
if (-not (Test-Path $raHasher)) {
    "== Fetching RAHasher (RetroAchievements' official release)"
    try {
        New-Item -ItemType Directory -Force (Split-Path $raHasher) | Out-Null
        $zip = Join-Path $env:TEMP "RAHasher-x64-Windows-1.8.5.zip"
        Invoke-WebRequest "https://github.com/RetroAchievements/RALibretro/releases/download/1.8.5/RAHasher-x64-Windows-1.8.5.zip" -OutFile $zip -UseBasicParsing
        $unz = Join-Path $env:TEMP "RAHasher-unzip"
        Expand-Archive $zip $unz -Force
        Copy-Item (Get-ChildItem $unz -Recurse -Filter RAHasher.exe | Select-Object -First 1).FullName $raHasher
    } catch { "   couldn't fetch RAHasher ($_): disc games are matched by name until it's there" }
}

"== Registering logon tasks for $User"
$python = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\pythonw.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName }
if (-not $python) { throw "Python 3 (pythonw.exe) not found - install it from python.org first" }
$ps = '--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File'
$tasks = [ordered]@{
    'RetroCloud Dashboard'            = @($python, "`"$Target\dashboard\server.py`"")
    'RetroCloud DS Save Bridge'       = @('conhost.exe', "$ps `"$Target\DsSaveBridge.ps1`"")
    'RetroCloud GBA Save Bridge'      = @('conhost.exe', "$ps `"$Target\GbaSaveBridge.ps1`"")
    'RetroCloud GBC Save Bridge'      = @('conhost.exe', "$ps `"$Target\GbcSaveBridge.ps1`"")
    'RetroCloud GB Save Bridge'       = @('conhost.exe', "$ps `"$Target\GbSaveBridge.ps1`"")
    'RetroCloud PS1 Save Bridge'      = @('conhost.exe', "$ps `"$Target\Ps1SaveBridge.ps1`"")
    'RetroCloud N64 Save Bridge'      = @('conhost.exe', "$ps `"$Target\N64SaveBridge.ps1`"")
    'RetroCloud 3DS Bridge'           = @($python, "`"$Target\threeds_bridge.py`"")
    'RetroCloud Switch Eden Bridge'   = @($python, "`"$Target\switch_eden_bridge.py`"")
    'RetroCloud Dolphin Phone Bridge' = @('conhost.exe', "$ps `"$Target\DolphinPhoneBridge.ps1`"")
}
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
foreach ($name in $tasks.Keys) {
    $exe, $arg = $tasks[$name]
    $action = New-ScheduledTaskAction -Execute $exe -Argument $arg -WorkingDirectory $(if ($name -eq 'RetroCloud Dashboard') { "$Target\dashboard" } else { $Target })
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
    if ($name -eq 'RetroCloud Dashboard') {
        # Watchdog: after an update the dashboard replaces itself and Task Scheduler stops tracking it, so try every
        # 5 minutes too. A try while it's running finds the port taken and leaves at once. (It restarts the bridges.)
        $trigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition
    }
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    "  $name"
}

"== Firewall: dashboard port $Port, local network only"
Get-NetFirewallRule -DisplayName 'Retro Cloud Dashboard' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'Retro Cloud Dashboard' -Direction Inbound -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null
"== Firewall: 3DS module check-ins on port 5010, local network only"
Get-NetFirewallRule -DisplayName 'Retro Cloud 3DS' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'Retro Cloud 3DS' -Direction Inbound -Protocol TCP -LocalPort 5010 -RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null

if ($NetworkSaves) {
    "== SMB client: no metadata caching (always read fresh timestamps from the network share)"
    $k = 'HKLM:\SYSTEM\CurrentControlSet\Services\LanmanWorkstation\Parameters'
    foreach ($n in 'FileInfoCacheLifetime', 'FileNotFoundCacheLifetime', 'DirectoryCacheLifetime') { New-ItemProperty -Path $k -Name $n -PropertyType DWord -Value 0 -Force | Out-Null }
    "   (takes effect after the next restart)"
}

if ($Reboot) { "== Restarting in 5 seconds"; shutdown.exe /r /t 5 /c 'Retro Cloud install'; return }
if ($NoStart) { return }
"== Starting Retro Cloud"
# The dashboard re-execs itself after an update, after which Task Scheduler no longer tracks it: stop any running
# copy first, or a second one starts and the old one keeps the port with stale code.
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*$Target\dashboard\server.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
foreach ($name in $tasks.Keys) { Start-ScheduledTask $name -ErrorAction SilentlyContinue }
$ip = (Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred | Where-Object { $_.InterfaceAlias -notmatch 'Loopback|vEthernet|Tailscale' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1).IPAddress
"Done. Dashboard: http://$($ip):$Port/"
