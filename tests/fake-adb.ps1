# Stand-in for adb.exe in tests\test-bridges.ps1 (the phone bridge calls it as & $Adb ...): the phone's storage is a
# sandbox folder, and its shell commands (find, stat, md5sum, touch, date, mkdir) run in Git Bash on that folder.
#   RC_FAKE_PHONE       folder standing for /storage/emulated/0
#   RC_FAKE_ADB_STATE   file listing the connected targets (ip:port), one per line
#   RC_FAKE_ADB_LISTEN  the port Wireless debugging "listens" on (connect only works there)
#   RC_FAKE_GAME_OPEN   set: Dolphin has a game open (dumpsys shows its EmulationActivity)
#   RC_FAKE_SERIAL      the phone's serial (getprop ro.serialno); the admin's Android Phone when unset
#   RC_FAKE_PUSH_FAIL   set: a push doesn't arrive (Wi-Fi dropping)
#   RC_FAKE_PULL_SHORT  set: a pull comes back cut short
$phone = $env:RC_FAKE_PHONE
$stateFile = $env:RC_FAKE_ADB_STATE
$bash = 'C:\Program Files\Git\bin\bash.exe'
$a = @($args)
$serial = $null
if ($a[0] -eq '-s') { $serial = $a[1]; $a = @($a | Select-Object -Skip 2) }
$bashPhone = '/' + $phone.Substring(0, 1).ToLower() + ($phone.Substring(2) -replace '\\', '/')
function On-Phone($p) { if ($p.StartsWith('/storage/emulated/0')) { Join-Path $phone ($p.Substring(19).TrimStart('/') -replace '/', '\') } else { $p } }
$connected = @(if (Test-Path $stateFile) { Get-Content $stateFile | Where-Object { $_ } })
switch ($a[0]) {
    'devices' { 'List of devices attached'; foreach ($c in $connected) { "$c`tdevice" } }
    'mdns'    { 'List of discovered mdns services' }
    'connect' {
        if ($env:RC_FAKE_ADB_LISTEN -and $a[1] -eq "127.0.0.1:$($env:RC_FAKE_ADB_LISTEN)") { Add-Content $stateFile $a[1]; "connected to $($a[1])" }
        else { "failed to connect to $($a[1])" }
    }
    'get-state' { if ($connected -contains $serial) { 'device' } else { 'error: device not found' } }
    'pull' {
        if ($env:RC_FAKE_PULL_SHORT) { $b = [IO.File]::ReadAllBytes((On-Phone $a[1])); [IO.File]::WriteAllBytes($a[2], [byte[]]$b[0..([int]($b.Length / 2))]) }   # Wi-Fi dropping mid-copy
        else { Copy-Item -LiteralPath (On-Phone $a[1]) $a[2] -Force -ErrorAction SilentlyContinue }
    }
    'push' {
        if ($env:RC_FAKE_PUSH_FAIL) { 'adb: error: failed to copy: connection reset'; return }
        $d = On-Phone $a[2]; New-Item -ItemType Directory -Force (Split-Path $d) | Out-Null; Copy-Item -LiteralPath $a[1] $d -Force
    }
    'shell' {
        $cmd = ($a | Select-Object -Skip 1) -join ' '
        if ($cmd -eq 'getprop ro.serialno') { if ($env:RC_FAKE_SERIAL) { $env:RC_FAKE_SERIAL } else { '0a1b2c3d' } }
        elseif ($cmd -like 'dumpsys*') {
            if ($env:RC_FAKE_GAME_OPEN) { '  mResumedActivity: ActivityRecord{1 u0 org.dolphinemu.dolphinemu/.activities.EmulationActivity t9}' }
        } else {
            # Git Bash's md5sum marks binary mode ("hash *file"); the phone's prints "hash  file"
            & $bash -c $cmd.Replace('/storage/emulated/0', $bashPhone) 2>$null | ForEach-Object { ("$_" -replace '^([0-9a-f]{32}) \*', '$1  ').Replace($bashPhone, '/storage/emulated/0') }
        }
    }
}
