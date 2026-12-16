# Turn off the Windows SMB client's metadata caches on the hub, then (optionally) reboot.
# By default Windows serves a file's size/timestamp and directory listings from a cache for ~10 s, so the
# bridges and Syncthing on the hub could act on stale information about NAS files. Saves are tiny, so
# always asking the NAS costs nothing. Needs to run elevated; takes effect after a reboot.
param([switch]$Reboot)
$k = 'HKLM:\SYSTEM\CurrentControlSet\Services\LanmanWorkstation\Parameters'
foreach ($n in 'FileInfoCacheLifetime', 'FileNotFoundCacheLifetime', 'DirectoryCacheLifetime') {
    New-ItemProperty -Path $k -Name $n -PropertyType DWord -Value 0 -Force | Out-Null
}
Get-ItemProperty $k | Select-Object FileInfoCacheLifetime, FileNotFoundCacheLifetime, DirectoryCacheLifetime | Format-List
if ($Reboot) { 'Rebooting in 5 seconds...'; shutdown.exe /r /t 5 /c 'Retro Cloud: SMB cache fix + bridge update' }
