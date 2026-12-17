# Sandbox tests for the twin-save bridges. Each bridge runs single iterations against throwaway folders;
# nothing touches real saves. Run:  powershell -ExecutionPolicy Bypass -File tests\test-bridges.ps1
$ErrorActionPreference = 'Stop'
$Repo = Split-Path (Split-Path $MyInvocation.MyCommand.Path)
$Root = Join-Path ([IO.Path]::GetTempPath()) ("retrocloud-test-" + (Get-Date -Format HHmmss)); New-Item -ItemType Directory $Root | Out-Null
$fail = 0
function Check($name, $cond) { if ($cond) { "  PASS $name" } else { "  FAIL $name"; $script:fail++ } }
function Rand([int]$n, [int]$seed) { $r = New-Object Random $seed; $b = New-Object byte[] $n; $r.NextBytes($b); ,$b }
function Put($path, [byte[]]$bytes, [int]$minsAgo) { [IO.File]::WriteAllBytes($path, $bytes); (Get-Item -LiteralPath $path).LastWriteTime = (Get-Date).AddMinutes(-$minsAgo) }
function Md5Of([byte[]]$b) { [BitConverter]::ToString([Security.Cryptography.MD5]::Create().ComputeHash($b)) }
function FH($p) { Md5Of ([IO.File]::ReadAllBytes($p)) }
function DsvData($p) { $b = [IO.File]::ReadAllBytes($p); $o = New-Object byte[] ($b.Length - 122); [Array]::Copy($b, $o, $o.Length); Md5Of $o }
function Backups($dir, $filter) { @(Get-ChildItem $dir -Filter $filter -EA SilentlyContinue).Count }
function Make-Runner($bridge, [hashtable]$repl, $dir) {
    Copy-Item (Join-Path $Repo 'bridges\lib\BridgeCore.ps1'), (Join-Path $Repo 'bridges\lib\RcSettings.ps1') $dir
    $src = Get-Content (Join-Path $Repo $bridge) -Raw
    foreach ($k in $repl.Keys) { $src = $src.Replace($k, $repl[$k]) }
    $src = $src.Replace('= Get-RcStKey', '= $null')   # (a test never talks to a real Syncthing)
    $src = $src.Replace('while ($true) {', 'foreach ($iter in 1) {').Replace('Start-Sleep -Seconds 5', '').Replace('Start-Sleep -Milliseconds 1500; ', '')
    if ($env:RC_PS_COVERAGE) {   # tests\run_all.py's record of which bridge functions ran: a breakpoint per function logs each call
        $leaf = Split-Path $bridge -Leaf
        $names = @(foreach ($m in [regex]::Matches($src, '(?m)^\s*function\s+([\w-]+)')) { "$leaf|$($m.Groups[1].Value)" })
        if ($src -match 'BridgeCore\.ps1') {   # only bridges that load the shared core run its functions
            $core = Get-Content (Join-Path $Repo 'bridges\lib\BridgeCore.ps1') -Raw
            $names += @(foreach ($m in [regex]::Matches($core, '(?m)^\s*function\s+([\w-]+)')) { "BridgeCore.ps1|$($m.Groups[1].Value)" })
        }
        $trace = foreach ($n in $names) {
            "Set-PSBreakpoint -Command '$($n.Split('|')[1])' -Action { [IO.File]::AppendAllText(`$env:RC_PS_COVERAGE, '$n' + [Environment]::NewLine) } | Out-Null" }
        $src = ($trace -join "`r`n") + "`r`n" + $src
    }
    $p = Join-Path $dir ("run-" + (Split-Path $bridge -Leaf)); Set-Content $p $src -Encoding UTF8; $p
}
function Run($p) { $ErrorActionPreference = 'Continue'; powershell -NoProfile -ExecutionPolicy Bypass -File $p 2>$null | Out-Null }
function Run2($p) { $ErrorActionPreference = 'Continue'; $src = Get-Content $p -Raw; $two = $src.Replace('foreach ($iter in 1) {', 'foreach ($iter in 1, 2) { if ($iter -eq 2) { Start-Sleep -Seconds 6 }'); $q = "$p.two.ps1"; Set-Content $q $two -Encoding UTF8; powershell -NoProfile -ExecutionPolicy Bypass -File $q 2>$null | Out-Null }
# What the dashboard does when the user picks a save: a marker per bridge saying "this exact data was chosen".
$CRoot = Join-Path $Root '_conflicts'   # = BridgeCore's default (two levels above each test's backups folder)
function PathId($path) { (Md5Of ([Text.Encoding]::UTF8.GetBytes($path.ToLowerInvariant().Replace('/', '\')))).Replace('-', '') }
function Choose($bridgeId, $path) {
    $dir = Join-Path $CRoot "chosen\$bridgeId"; New-Item -ItemType Directory $dir -Force | Out-Null
    $md5 = (FH $path).Replace('-', '')
    [IO.File]::WriteAllText((Join-Path $dir "$(PathId $path).json"), "{`"path`": `"x`", `"md5`": `"$md5`"}")
}
function Held($bridgeId) { @(Get-ChildItem (Join-Path $CRoot 'held') -Filter "$bridgeId-*.json" -EA SilentlyContinue) }
function Common($d) { @{ "(Get-RcDashboardUrl)" = "''"; "'http://192.168.50.10:8790'" = "''" } }

function DsvOf([byte[]]$raw) {
    $snip = [Text.Encoding]::ASCII.GetBytes('|<--Snip above here to create a raw sav by excluding this DeSmuME savedata footer:')
    $ms = New-Object IO.MemoryStream; $w = New-Object IO.BinaryWriter($ms); $w.Write($raw); $w.Write($snip)
    $w.Write([int]$raw.Length); $w.Write([int]$raw.Length); $w.Write([int]0); $w.Write([int]3); $w.Write([int]$raw.Length); $w.Write([int]0)
    $w.Write([Text.Encoding]::ASCII.GetBytes('|-DESMUME SAVE-|')); $w.Flush(); ,$ms.ToArray() }

# ---------------- DS ----------------
"DS bridge"
$d = Join-Path $Root 'ds'; $dsv = Join-Path $d 'advanced_drastic\saves'; $bk = Join-Path $d 'backups'; New-Item -ItemType Directory $dsv -Force | Out-Null
$repl = Common $d; $repl += @{ "(Get-RcSaveDir 'nds')" = "'$d'"; "(Get-RcHubFile 'DsSaveBridge.log')" = "'$d\log.txt'"
    "(Get-RcHubFile 'DsSaveBridge.state.json')" = "'$d\state.json'"; "(Get-RcBackupDir 'DS')" = "'$bk'" }
$r = Make-Runner 'bridges\hub\DsSaveBridge.ps1' $repl $d
$v1 = Rand 524288 1; $v2 = Rand 524288 2; $v3 = Rand 524288 3; $v4 = Rand 524288 4; $v5 = Rand 524288 5
Put "$dsv\G.dsv" (DsvOf $v1) 60; Run $r
Check "missing twin is not created on the first pass (NAS may be briefly unreadable)" (-not (Test-Path "$d\G.sav")); Run2 $r
Check "only .dsv -> .sav created with the same data" ((Test-Path "$d\G.sav") -and (FH "$d\G.sav") -eq (Md5Of $v1))
Put "$d\G.sav" $v2 50; Run $r
Check "PC saved new progress -> handheld .dsv updated" ((DsvData "$dsv\G.dsv") -eq (Md5Of $v2))
Check "  .dsv keeps a valid 122-byte footer" ((Get-Item "$dsv\G.dsv").Length -eq 524410)
Check "  the overwritten .dsv was backed up" ((Backups $bk 'G~*.dsv') -ge 1)
Put "$dsv\G.dsv" (DsvOf $v3) 55; Run $r
Check "handheld saved new progress with an OLDER timestamp -> still wins" ((FH "$d\G.sav") -eq (Md5Of $v3))
# Tonight's bug: the handheld loaded an old save before the new one arrived and wrote it back on exit.
Put "$dsv\G.dsv" (DsvOf $v2) 1; Run $r
Check "handheld writes back an OLDER save (newest timestamp) -> rejected" ((FH "$d\G.sav") -eq (Md5Of $v3))
Check "  and the current save is pushed back to the handheld" ((DsvData "$dsv\G.dsv") -eq (Md5Of $v3))
Check "  and the stale copy was kept as a backup" ((Backups $bk 'G~*~stale.dsv') -ge 1)
Put "$d\G.sav" $v4 3; Put "$dsv\G.dsv" (DsvOf $v5) 10; Run $r
$h = Held 'ds'
Check "both sides changed to new data -> HELD: neither side overwritten" ((FH "$d\G.sav") -eq (Md5Of $v4) -and (DsvData "$dsv\G.dsv") -eq (Md5Of $v5))
$rec = if ($h.Count) { Get-Content $h[0].FullName -Raw | ConvertFrom-Json }
Check "  a conflict record lists both versions for the dashboard" ($h.Count -eq 1 -and @($rec.versions).Count -eq 2 -and $rec.folder -eq 'ds-melonds')
Put "$d\G.sav" $v1 2; Run $r
Check "  still held after one side saves again (record refreshed)" ((DsvData "$dsv\G.dsv") -eq (Md5Of $v5) -and (Held 'ds').Count -eq 1)
Choose 'ds' "$dsv\G.dsv"; Remove-Item $h[0].FullName; Run $r
Check "user picks the handheld version on the dashboard -> it goes to the PC side" ((FH "$d\G.sav") -eq (Md5Of $v5))
Check "  the PC version was backed up first" ((Backups $bk 'G~*~chosen.sav') -ge 1)
Run $r
Check "  once in step, the choice and the conflict are cleared" (-not (Test-Path (Join-Path $CRoot "chosen\ds\$(PathId "$dsv\G.dsv").json")) -and (Held 'ds').Count -eq 0)
Put "$d\G.sav" $v3 1; Choose 'ds' "$d\G.sav"; Run $r
Check "an OLDER save chosen on the dashboard (a save slot made active) is not rejected as stale" ((DsvData "$dsv\G.dsv") -eq (Md5Of $v3))
Run $r
$before = (Get-Item "$d\G.sav").LastWriteTime; Run $r
Check "in sync -> nothing rewritten" ((Get-Item "$d\G.sav").LastWriteTime -eq $before)
# the user chooses the save that's already everywhere, plays it on the handheld and saves: that's new progress
Choose 'ds' "$d\G.sav"; Start-Sleep -Seconds 6
$v6 = Rand 524288 6; Put "$dsv\G.dsv" (DsvOf $v6) 0; Start-Sleep -Seconds 4; Run $r
Check "a save made on the other side after a dashboard choice is new progress: it syncs, the choice doesn't overwrite it" ((FH "$d\G.sav") -eq (Md5Of $v6) -and (DsvData "$dsv\G.dsv") -eq (Md5Of $v6))
Check "  and the choice is done (its marker is gone)" (-not (Test-Path (Join-Path $CRoot "chosen\ds\$(PathId "$d\G.sav").json")))
$w1 = Rand 8192 61; $w2 = Rand 8192 62; $w3 = Rand 8192 63
Put "$d\H.sav" $w1 10; Run2 $r
Put "$d\H.sav" $w2 3; Put "$dsv\H.dsv" (DsvOf $w3) 2; Run $r
Check "a new conflict is held" ((Held 'ds').Count -eq 1)
Put "$d\H.sav" $w3 1; Run $r   # both copies end up the same save (e.g. copied by hand): nothing left to choose
Check "  when both copies end up the same, the held conflict clears itself (no one has to delete it)" ((Held 'ds').Count -eq 0 -and (Select-String -Path "$d\log.txt" -Pattern 'H : conflict settled' -Quiet))
Check "each state save also writes it as .bak, and leaves no .tmp" ((Test-Path "$d\state.json.bak") -and -not (Test-Path "$d\state.json.tmp"))
[IO.File]::WriteAllBytes("$d\state.json", (New-Object byte[] 2048))   # what NTFS can leave after a power cut
$w4 = Rand 8192 64; Put "$d\H.sav" $w4 0; Run2 $r
Check "a damaged state file: carried on from its .bak copy, so a new save syncs instead of being held as a first meeting" ((DsvData "$dsv\H.dsv") -eq (Md5Of $w4) -and (Held 'ds').Count -eq 0 -and (Select-String -Path "$d\log.txt" -Pattern 'state file was damaged: carried on' -Quiet))
# a device whose clock is behind: its new save carries an OLD time, but it's still new progress after a dashboard choice
Run $r; Choose 'ds' "$d\H.sav"; $w5 = Rand 8192 65; Put "$dsv\H.dsv" (DsvOf $w5) 30; Run $r
Check "a save made after a dashboard choice on a device whose clock is behind is new progress (decided by content, not its time)" (
    (FH "$d\H.sav") -eq (Md5Of $w5) -and (DsvData "$dsv\H.dsv") -eq (Md5Of $w5))
# a choice on a pair the bridge has never compared (nothing remembered): the files' times are all there is to go by
$z1 = Rand 8192 72; $z2 = Rand 8192 73; Put "$d\Z.sav" $z1 20; Put "$dsv\Z.dsv" (DsvOf $z2) 20; Choose 'ds' "$d\Z.sav"; Run $r
Check "a choice on a pair never compared before wins over a copy older than the choice" ((DsvData "$dsv\Z.dsv") -eq (Md5Of $z1))
# one save that can't be written (held open by another program) doesn't stop the others; it's tried again next pass
$k1 = Rand 8192 66; $k2 = Rand 8192 67; $l1 = Rand 8192 68; $l2 = Rand 8192 69
Put "$d\K.sav" $k1 30; Put "$dsv\K.dsv" (DsvOf $k1) 30; Put "$d\L.sav" $l1 30; Put "$dsv\L.dsv" (DsvOf $l1) 30; Run $r
Put "$d\K.sav" $k2 5; Put "$d\L.sav" $l2 5
$held = [IO.File]::Open("$dsv\K.dsv", 'Open', 'Read', 'Read')   # can be read, can't be replaced (like Syncthing hashing it)
try { Run $r } finally { $held.Dispose() }
Check "a save that can't be replaced right now: left whole, no temporary file left, nothing recorded as done" (
    (DsvData "$dsv\K.dsv") -eq (Md5Of $k1) -and -not (Test-Path "$dsv\K.dsv.bridge-tmp") -and
    (Select-String -Path "$d\log.txt" -Pattern 'K : couldn''t be synced this pass' -Quiet))
Check "  the bridge's other saves still synced on that pass" ((DsvData "$dsv\L.dsv") -eq (Md5Of $l2))
Run $r
Check "  the next pass puts it in place" ((DsvData "$dsv\K.dsv") -eq (Md5Of $k2))
$lockFile = [IO.File]::Open("$d\L.sav", 'Open', 'ReadWrite', 'None')   # can't even be read
Put "$dsv\K.dsv" (DsvOf (Rand 8192 71)) 4
try { Run $r } finally { $lockFile.Dispose() }
Check "  a save that can't be read is skipped too; the rest carry on" ((FH "$d\K.sav") -eq (DsvData "$dsv\K.dsv") -and
    (Select-String -Path "$d\log.txt" -Pattern 'L : couldn''t be synced this pass' -Quiet))
Check "  every save written leaves no temporary file" (-not (Get-ChildItem $d -Recurse -Filter '*.bridge-tmp') -and -not (Get-ChildItem $bk -Filter '*.part'))
# two hubs on one PC (the wizard's --instance): each bridge's one-copy lock carries its hub's folder
$env:RC_HUB_DIR = 'C:\RetroCloud'; . (Join-Path $Repo 'bridges\lib\RcSettings.ps1'); $l1 = Get-RcLockName 'ds'
$env:RC_HUB_DIR = 'D:\RetroCloud Sandbox\'; . (Join-Path $Repo 'bridges\lib\RcSettings.ps1'); $l2 = Get-RcLockName 'ds'
Remove-Item Env:RC_HUB_DIR
Check "two hubs on one PC get different bridge locks (one doesn't stop the other's bridges)" ($l1 -ne $l2 -and $l1 -like 'Global\RetroCloud-bridge-ds-*')
# RetroArch's melonDS DS core keeps the same raw save as <rom>.srm: a .srm twin beside each .sav
Check "every DS .sav also has a RetroArch .srm twin with the same data" ((Test-Path "$d\G.srm") -and (FH "$d\G.srm") -eq (FH "$d\G.sav"))
$m1 = Rand 8192 81; $m2 = Rand 8192 82
Put "$d\M.srm" $m1 30; Run2 $r; Start-Sleep -Seconds 4; Run2 $r
Check "a save made only in RetroArch (.srm) reaches melonDS (.sav) and the handheld (.dsv)" (
    (FH "$d\M.sav") -eq (Md5Of $m1) -and (DsvData "$dsv\M.dsv") -eq (Md5Of $m1))
Put "$d\M.srm" $m2 0; Start-Sleep -Seconds 4; Run $r; Start-Sleep -Seconds 4; Run $r
Check "  new progress in RetroArch reaches the other two" ((FH "$d\M.sav") -eq (Md5Of $m2) -and (DsvData "$dsv\M.dsv") -eq (Md5Of $m2))
Check "  and the replaced .sav was backed up first" ((Backups $bk 'M~*.sav') -ge 1)

"DS bridge (backups can't be written)"
$d = Join-Path $Root 'dsnobk'; $dsv = Join-Path $d 'advanced_drastic\saves'; New-Item -ItemType Directory $dsv -Force | Out-Null
Set-Content (Join-Path $d 'not-a-folder') 'x'
$repl = Common $d; $repl += @{ "(Get-RcSaveDir 'nds')" = "'$d'"; "(Get-RcHubFile 'DsSaveBridge.log')" = "'$d\log.txt'"
    "(Get-RcHubFile 'DsSaveBridge.state.json')" = "'$d\state.json'"; "(Get-RcBackupDir 'DS')" = "'$d\not-a-folder\DS'" }
$r = Make-Runner 'bridges\hub\DsSaveBridge.ps1' $repl $d
$n1 = Rand 8192 91; $n2 = Rand 8192 92
Put "$d\N.sav" $n1 30; Put "$dsv\N.dsv" (DsvOf $n1) 30; Run $r
Put "$d\N.sav" $n2 5; Run $r
Check "the backup can't be made -> the save it would replace is left alone (never overwritten without its backup)" (
    (DsvData "$dsv\N.dsv") -eq (Md5Of $n1) -and (Select-String -Path "$d\log.txt" -Pattern "couldn't back up N.dsv" -Quiet))

# ---------------- GBC / GBA ----------------
foreach ($t in @(
    @{ n = 'GBC'; s = 'bridges\hub\GbcSaveBridge.ps1'; sav = 'gbc'; srm = 'gbc'; bkName = 'GBC'; srcDir = "(Get-RcSaveDir 'gbc')"; log = "(Get-RcHubFile 'GbcSaveBridge.log')"; st = "(Get-RcHubFile 'GbcSaveBridge.state.json')" },
    @{ n = 'GB'; s = 'bridges\hub\GbSaveBridge.ps1'; sav = 'gb'; srm = 'gb'; bkName = 'GB'; srcDir = "(Get-RcSaveDir 'gb')"; log = "(Get-RcHubFile 'GbSaveBridge.log')"; st = "(Get-RcHubFile 'GbSaveBridge.state.json')" },
    @{ n = 'GBA'; s = 'bridges\hub\GbaSaveBridge.ps1'; sav = 'gba'; srm = 'gba'; bkName = 'GBA'; srcDir = "(Get-RcSaveDir 'gba')"; log = "(Get-RcHubFile 'GbaSaveBridge.log')"; st = "(Get-RcHubFile 'GbaSaveBridge.state.json')" })) {
    "$($t.n) bridge"
    $d = Join-Path $Root $t.n.ToLower(); $sd = Join-Path $Root $t.sav; $rd = Join-Path $Root $t.srm; $bk = Join-Path $d 'backups'
    New-Item -ItemType Directory $d, $sd, $rd -Force | Out-Null
    $repl = Common $d; $repl["(Get-RcBackupDir '$($t.bkName)')"] = "'$bk'"
    $repl[$t.srcDir] = "'$d'"; $repl[$t.log] = "'$d\log.txt'"; $repl[$t.st] = "'$d\state.json'"
    $r = Make-Runner $t.s $repl $d
    $a1 = Rand 32768 11; $a2 = Rand 32768 12; $a3 = Rand 32768 13; $a4 = Rand 32768 14
    Put "$rd\X.srm" $a1 60; Run2 $r
    Check "only .srm -> .sav created" ((Test-Path "$sd\X.sav") -and (FH "$sd\X.sav") -eq (Md5Of $a1))
    Put "$sd\X.sav" $a2 50; Run $r
    Check "PC .sav new progress -> .srm updated" ((FH "$rd\X.srm") -eq (Md5Of $a2))
    Put "$rd\X.srm" $a3 55; Run $r
    Check ".srm new progress with OLDER timestamp -> still wins" ((FH "$sd\X.sav") -eq (Md5Of $a3))
    Put "$rd\X.srm" $a2 1; Run $r
    Check ".srm written back to an OLDER save -> rejected, current restored" ((FH "$sd\X.sav") -eq (Md5Of $a3) -and (FH "$rd\X.srm") -eq (Md5Of $a3))
    Check "  stale copy kept as a backup" ((Backups $bk 'X~*~stale.srm') -ge 1)
    $nb = Backups $bk 'X~*.srm'; Put "$rd\X.srm" $a2 1; Run $r
    Check "  the same old save written back again: refused again, but not backed up a second time" ((FH "$rd\X.srm") -eq (Md5Of $a3) -and (Backups $bk 'X~*.srm') -eq $nb)
    Put "$rd\X.sync-conflict-20261029-000000-ABCDEFG.srm" $a4 30; Run $r
    Check "sync-conflict files ignored" (-not (Test-Path "$sd\X.sync-conflict-20261029-000000-ABCDEFG.sav"))
    $a5 = Rand 32768 15; Put "$sd\X.sav" $a5 (-660); Run2 $r
    Check "a .sav dated in the future (a 3DS's local clock) is re-dated and synced, not skipped for ever" ((FH "$rd\X.srm") -eq (Md5Of $a5) -and (Get-Item "$sd\X.sav").LastWriteTimeUtc -le [DateTime]::UtcNow.AddMinutes(1))
}

# ---------------- GB/GBC: cartridge clock data (Pokemon Gold/Silver/Crystal) ----------------
"GBC bridge (clock data after the save)"
$d = Join-Path $Root 'gbcrtc'; $bk = Join-Path $d 'backups'
New-Item -ItemType Directory $d -Force | Out-Null
$repl = Common $d; $repl["(Get-RcBackupDir 'GBC')"] = "'$bk'"
$repl["(Get-RcSaveDir 'gbc')"] = "'$d'"; $repl["(Get-RcHubFile 'GbcSaveBridge.log')"] = "'$d\log.txt'"; $repl["(Get-RcHubFile 'GbcSaveBridge.state.json')"] = "'$d\state.json'"
$r = Make-Runner 'bridges\hub\GbcSaveBridge.ps1' $repl $d
function WithClock([byte[]]$ram, [int]$seed) { $c = Rand 48 $seed; $o = New-Object byte[] ($ram.Length + 48); [Array]::Copy($ram, $o, $ram.Length); [Array]::Copy($c, 0, $o, $ram.Length, 48); ,$o }
function RamOf($p) { $b = [IO.File]::ReadAllBytes($p); $o = New-Object byte[] ([Math]::Min($b.Length, 32768)); [Array]::Copy($b, $o, $o.Length); Md5Of $o }
$c1 = Rand 32768 41; $c2 = Rand 32768 42
Put "$d\C.sav" (WithClock $c1 51) 60; Put "$d\C.srm" $c1 60; Run $r
Check "a .sav with VBA-M's clock and a Gambatte .srm with the same RAM are in step: nothing copied" ((Get-Item "$d\C.srm").Length -eq 32768 -and (Backups $bk 'C~*') -eq 0)
Put "$d\C.srm" $c2 50; Run $r
Check "the handheld saved -> the .sav gets the new RAM and keeps its own clock bytes" ((RamOf "$d\C.sav") -eq (Md5Of $c2) -and (Get-Item "$d\C.sav").Length -eq 32816)
Put "$d\C.sav" (WithClock $c1 52) 1; Run $r
Check "the PC writes back the OLD save with a fresh clock -> still recognised as old and rejected" ((RamOf "$d\C.sav") -eq (Md5Of $c2) -and (FH "$d\C.srm") -eq (Md5Of $c2))
$c3 = Rand 32768 43; Put "$d\C.sav" (WithClock $c3 53) 1; Run $r
Check "the PC saves new progress -> the .srm gets just the RAM (no clock bytes Gambatte can't use)" ((FH "$d\C.srm") -eq (Md5Of $c3) -and (Get-Item "$d\C.srm").Length -eq 32768)

# Pokemon Gold/Silver/Crystal rewrite their scratch RAM (the first 0x600 bytes) just by being opened
function Crystal([int]$seed, [int]$scratchSeed, [int]$progress = 0) {
    $r = Rand 32768 $seed; $x = Rand 0x600 $scratchSeed; [Array]::Copy($x, $r, 0x600)
    $r[0x2100] = [byte]$progress
    $sum = 0; for ($i = 0x2009; $i -le 0x2B82; $i++) { $sum += $r[$i] }
    $r[0x2D0D] = [byte]($sum -band 0xFF); $r[0x2D0E] = [byte](($sum -shr 8) -band 0xFF)
    ,$r }
$p1 = Crystal 61 1; $p1b = Crystal 61 2
Put "$d\P.srm" $p1 60; Put "$d\P.sav" (WithClock $p1 54) 60; Run $r
Put "$d\P.sav" (WithClock $p1b 55) 5; Run $r
Check "Crystal opened on the PC without saving (only its scratch RAM differs): not new progress, nothing copied or backed up" (
    (FH "$d\P.srm") -eq (Md5Of $p1) -and (Backups $bk 'P~*') -eq 0)
$p2 = Crystal 61 3 9; Put "$d\P.sav" (WithClock $p2 56) 4; Run $r
Check "  a real save (its checksummed data changed) still goes over" ((FH "$d\P.srm") -eq (Md5Of $p2))
$o1 = Rand 32768 62; $o2 = Rand 32768 63; [Array]::Copy($o1, 0x600, $o2, 0x600, 32768 - 0x600)
Put "$d\O.srm" $o1 60; Put "$d\O.sav" (WithClock $o1 57) 60; Run $r
Put "$d\O.sav" (WithClock $o2 58) 3; Run $r
Check "  another game whose first bytes change is real progress (only a save passing Pokemon's checksum is treated so)" ((FH "$d\O.srm") -eq (Md5Of $o2))
# a pair remembered before this way of comparing: the side still holding that save translates it, so only real progress moves
$q1 = Crystal 64 4; $q2 = Crystal 64 4 7
Put "$d\Q.srm" $q1 60; Put "$d\Q.sav" (WithClock $q1 59) 60; Run $r
$stq = Get-Content "$d\state.json" -Raw | ConvertFrom-Json
$old = (Md5Of $q1).Replace('-', '')
$stq.PSObject.Properties | Where-Object { $_.Name -like '*Q*' } | ForEach-Object { $_.Value.base = $old.ToUpper() }
[IO.File]::WriteAllText("$d\state.json", ($stq | ConvertTo-Json -Depth 6))
Put "$d\Q.sav" (WithClock $q2 60) 2; Run $r
Check "  a pair remembered the old way isn't taken for both changed: the new save goes over" ((FH "$d\Q.srm") -eq (Md5Of $q2) -and -not (Select-String -Path "$d\log.txt" -Pattern '^.*Q.*\bheld\b' -Quiet))

# ---------------- GBA: Pokemon save counter ----------------
"GBA bridge (Pokemon save counter)"
function Gen3Save([int]$counter, [int]$seed) {
    $b = Rand 131072 $seed
    for ($s = 0; $s -lt 28; $s++) { $o = $s * 0x1000
        [BitConverter]::GetBytes([uint16]($s % 14)).CopyTo($b, $o + 0xFF4)
        [BitConverter]::GetBytes([uint32]0x08012025).CopyTo($b, $o + 0xFF8)
        [BitConverter]::GetBytes([uint32]$(if ($s -lt 14) { $counter } else { $counter - 1 })).CopyTo($b, $o + 0xFFC) }
    ,$b }
$d = Join-Path $Root 'gba3'; $bk = Join-Path $d 'backups'; New-Item -ItemType Directory $d -Force | Out-Null
$repl = Common $d; $repl += @{ "(Get-RcSaveDir 'gba')" = "'$d'"; "(Get-RcHubFile 'GbaSaveBridge.log')" = "'$d\log.txt'"
    "(Get-RcHubFile 'GbaSaveBridge.state.json')" = "'$d\state.json'"; "(Get-RcBackupDir 'GBA')" = "'$bk'" }
$r = Make-Runner 'bridges\hub\GbaSaveBridge.ps1' $repl $d
$s5a = Gen3Save 5 31; $s5b = Gen3Save 5 32; $s6 = Gen3Save 6 33
Put "$d\P.sav" $s5a 60; Put "$d\P.srm" $s5b 1; Run $r
Check "same save counter, different bytes (game opened + closed) -> nothing copied" ((FH "$d\P.sav") -eq (Md5Of $s5a) -and (FH "$d\P.srm") -eq (Md5Of $s5b))
Put "$d\P.srm" $s6 70; Run $r
Check "higher save counter wins even with an OLDER timestamp" ((FH "$d\P.sav") -eq (Md5Of $s6))
Put "$d\P.sav" $s5a 1; Run $r
Check "lower save counter written back (newest timestamp) -> rejected" ((FH "$d\P.sav") -eq (Md5Of $s6) -and (FH "$d\P.srm") -eq (Md5Of $s6))
$s7 = Gen3Save 7 34; $s8 = Gen3Save 8 35; Put "$d\P.sav" $s7 2; Put "$d\P.srm" $s8 1; Run $r
Check "both sides saved since they agreed (save #7 and #8) -> HELD, not 'higher wins'" ((FH "$d\P.sav") -eq (Md5Of $s7) -and (FH "$d\P.srm") -eq (Md5Of $s8) -and (Held 'gba').Count -eq 1)
# both offline, each saved once: the same save count, but both past the one they agreed on -> two different games
$e5 = Gen3Save 5 37; Put "$d\E.sav" $e5 30; Put "$d\E.srm" $e5 30; Run $r
$e6a = Gen3Save 6 38; $e6b = Gen3Save 6 39; Put "$d\E.sav" $e6a 3; Put "$d\E.srm" $e6b 2; Run $r
$eHeld = @(Held 'gba' | Where-Object { (Get-Content $_.FullName -Raw | ConvertFrom-Json).key -like '*E*' })
Check "both saved once on their own (both now save #6, they agreed on #5) -> HELD, neither overwritten" ((FH "$d\E.sav") -eq (Md5Of $e6a) -and (FH "$d\E.srm") -eq (Md5Of $e6b) -and $eHeld.Count -eq 1)
# the bad-save guard: a copy that turns blank (a failed write, a wiped cartridge) never replaces the good one
$q9 = Gen3Save 9 36; Put "$d\Q.sav" $q9 5; Run $r; Put "$d\Q.srm" $q9 4; Run $r
$blankQ = New-Object byte[] 131072; for ($i = 0; $i -lt $blankQ.Length; $i++) { $blankQ[$i] = 0xFF }
Put "$d\Q.srm" $blankQ 1; Run $r
$qHeld = @(Held 'gba' | Where-Object { (Get-Content $_.FullName -Raw | ConvertFrom-Json).key -like '*Q*' })
Check "a copy that turns blank is held back with the reason; the good copy is untouched" ((FH "$d\Q.sav") -eq (Md5Of $q9) -and $qHeld.Count -eq 1 -and ((Get-Content $qHeld[0].FullName -Raw | ConvertFrom-Json).reason -match 'blank'))
# backups are kept by the time in their names: a copied file keeps the save's own (device) time, which can be anything
$y1 = Rand 4096 95; $y2 = Rand 4096 96; Put "$d\Y.sav" $y1 30; Put "$d\Y.srm" $y1 30; Run $r
for ($i = 0; $i -lt 26; $i++) { $f = Join-Path $bk ("Y~202001{0:00}-000000~replaced.sav" -f ($i + 1)); [IO.File]::WriteAllBytes($f, (Rand 16 $i)); (Get-Item $f).LastWriteTime = (Get-Date).AddDays(-$i) }
Put "$d\Y.srm" $y2 5; Run $r
$ys = @(Get-ChildItem $bk -Filter 'Y~*.sav' | ForEach-Object Name | Sort-Object)
Check "old backups go by the time in their names (newest name kept), not the file's own time" (
    $ys.Count -eq 25 -and $ys[0] -eq 'Y~20200103-000000~replaced.sav' -and ($ys | Where-Object { $_ -notlike 'Y~2020*' }).Count -eq 1)
# one copy of each bridge at a time: a second one leaves quietly while the first runs
$env:RC_HUB_DIR = $d; . (Join-Path $d 'RcSettings.ps1'); $lockName = Get-RcLockName 'gba'; Remove-Item Env:RC_HUB_DIR   # this test hub's GBA lock
$lock = New-Object Threading.Mutex($true, $lockName)
$y3 = Rand 4096 97; Put "$d\Y.srm" $y3 5
$r1 = Make-Runner 'bridges\hub\GbaSaveBridge.ps1' ($repl + @{ '$SettleMs     = 3000' = '$SettleMs     = 3000; $LockWaitSec = 1' }) $d
try { Run $r1 } finally { $lock.ReleaseMutex(); $lock.Dispose() }
Check "a second copy of a bridge doesn't run while one is (and says why)" ((FH "$d\Y.sav") -eq (Md5Of $y2) -and (Select-String -Path "$d\log.txt" -Pattern 'already running: this one stops' -Quiet))
Run $r1
Check "  once the first has let go it runs" ((FH "$d\Y.sav") -eq (Md5Of $y3))

"Bridge restarting after a deploy"
$pd = Join-Path $Root 'restart'; New-Item -ItemType Directory $pd -Force | Out-Null
Copy-Item (Join-Path $Repo 'bridges\lib\BridgeCore.ps1'), (Join-Path $Repo 'bridges\lib\RcSettings.ps1') $pd
Set-Content (Join-Path $pd 'bridge.ps1') @"
`$BridgeId = 'restarttest'; `$Log = '$pd\log.txt'; `$StateFile = '$pd\state.json'; `$BackupDir = '$pd\b\x'
. '$pd\BridgeCore.ps1'
Restart-IfUpdated `$PSCommandPath
Add-Content -LiteralPath `$PSCommandPath '{ a half-copied line'
Restart-IfUpdated `$PSCommandPath
Add-Content '$pd\log.txt' 'still running'
"@
Run (Join-Path $pd 'bridge.ps1')
Check "an updated script that doesn't parse (caught half-copied): the running copy carries on instead of restarting into it" (
    (Select-String -Path "$pd\log.txt" -Pattern "doesn't read as PowerShell" -Quiet) -and (Select-String -Path "$pd\log.txt" -Pattern 'still running' -Quiet) -and
    -not (Select-String -Path "$pd\log.txt" -Pattern 'restarting with the new version' -Quiet))

# ---------------- PS1 ----------------
"PS1 bridge"
$d = Join-Path $Root 'ps1'; $bk = Join-Path $d 'backups'; New-Item -ItemType Directory $d -Force | Out-Null
$repl = Common $d; $repl += @{ "(Get-RcSaveDir 'ps1')" = "'$d'"; "(Get-RcHubFile 'Ps1SaveBridge.log')" = "'$d\log.txt'"
    "(Get-RcHubFile 'Ps1SaveBridge.state.json')" = "'$d\state.json'"; "(Get-RcBackupDir 'PS1')" = "'$bk'" }
$ps1roms = Join-Path $Root 'ps1roms'; New-Item -ItemType Directory $ps1roms -Force | Out-Null
$repl["(Get-RcLibraryDir 'ps1')"] = "'$ps1roms'"
$r = Make-Runner 'bridges\hub\Ps1SaveBridge.ps1' $repl $d
$c1 = Rand 131072 21; $c2 = Rand 131072 22; $c3 = Rand 131072 23
Put "$d\Game (USA).srm" $c1 60; Run2 $r
Check "only .srm -> 'Game (USA)_1.mcd' created" ((Test-Path "$d\Game (USA)_1.mcd") -and (FH "$d\Game (USA)_1.mcd") -eq (Md5Of $c1))
Put "$d\Game (USA)_1.mcd" $c2 50; Run $r
Check "PC card new progress -> handheld .srm updated" ((FH "$d\Game (USA).srm") -eq (Md5Of $c2))
Put "$d\Game (USA).srm" $c1 1; Run $r
Check "RetroArch re-writes the OLD card on exit -> rejected" ((FH "$d\Game (USA)_1.mcd") -eq (Md5Of $c2) -and (FH "$d\Game (USA).srm") -eq (Md5Of $c2))
Put "$d\Solo (Europe)_1.mcd" $c3 60; Run $r
Check "PC-only card left alone (no guessed .srm name)" (-not (Get-ChildItem $d -Filter 'Solo*.srm'))
function McCard([bool]$used, [int]$seed) { $b = Rand 131072 $seed; $b[0] = 0x4D; $b[1] = 0x43
    for ($i = 1; $i -le 15; $i++) { $b[$i * 128] = if ($used -and $i -eq 1) { 0x51 } else { 0xA0 } }; ,$b }
Set-Content "$ps1roms\Hero (USA).cue" 'FILE "Hero (USA).bin" BINARY'
$hc = McCard $true 24; Put "$d\Hero (USA)_1.mcd" $hc 60; Run2 $r
Check "PC-only card with one matching game in the PS1 library -> the handheld's '<game>.srm' is made from it" ((Test-Path "$d\Hero (USA).srm") -and (FH "$d\Hero (USA).srm") -eq (Md5Of $hc))
$ec = McCard $false 25; $fc = McCard $true 26
Put "$d\Fresh (USA)_1.mcd" $fc 60; Put "$d\Fresh (USA).srm" $ec 60; Run2 $r
Check "a freshly formatted empty card on the handheld counts as no save: the PC's card fills it, no conflict held" ((FH "$d\Fresh (USA).srm") -eq (Md5Of $fc) -and -not (@(Held 'ps1') | Where-Object { (Get-Content $_.FullName -Raw) -match 'fresh' }))
$tw = McCard $true 27; $tw2 = McCard $true 28
Put "$d\Twin (Europe).srm" $tw 60; Put "$d\Twin (Europe)_1.mcd" $tw 60; Run $r
Put "$d\Twin (Europe) (Rev 1)_1.mcd" $tw2 40; Run $r
Check "DuckStation's own card beside the one the bridge made: ours is retired (backed up), DuckStation's is paired" (-not (Test-Path "$d\Twin (Europe)_1.mcd") -and (Backups $bk 'Twin (Europe)_1~*~retired.mcd') -ge 1 -and (Test-Path "$d\Twin (Europe) (Rev 1)_1.mcd"))

# ---------------- N64 ----------------
"N64 bridge"
function Pj64Md5([byte[]]$z) { $n = New-Object byte[] $z.Length; for ($i = 0; $i -lt $z.Length; $i += 4) { $n[$i] = $z[$i+3]; $n[$i+1] = $z[$i+2]; $n[$i+2] = $z[$i+1]; $n[$i+3] = $z[$i] }; (Md5Of $n).Replace('-', '') }
function FakeRom([string]$name, [int]$seed) { $b = Rand 0x10000 $seed; $b[0] = 0x80; $b[1] = 0x37; $b[2] = 0x12; $b[3] = 0x40
    $nm = [Text.Encoding]::ASCII.GetBytes($name.PadRight(20)); [Array]::Copy($nm, 0, $b, 0x20, 20); ,$b }
function Srm([hashtable]$at) { $img = New-Object byte[] 0x48800; for ($i = 0; $i -lt $img.Length; $i++) { $img[$i] = 0xFF }
    foreach ($k in $at.Keys) { [Array]::Copy($at[$k], 0, $img, [int]$k, $at[$k].Length) }; ,$img }
function Region($path, [int]$off, [int]$len) { $b = [IO.File]::ReadAllBytes($path); $o = New-Object byte[] $len; [Array]::Copy($b, $off, $o, 0, $len); ,$o }
function Pad([byte[]]$b, [int]$len, [byte]$fill) { $o = New-Object byte[] $len; for ($i = 0; $i -lt $len; $i++) { $o[$i] = $fill }; [Array]::Copy($b, $o, [Math]::Min($b.Length, $len)); ,$o }
$d = Join-Path $Root 'n64'; $roms = Join-Path $Root 'n64roms'; $bk = Join-Path $d 'backups'; New-Item -ItemType Directory $d, $roms -Force | Out-Null
$repl = Common $d; $repl += @{ "(Get-RcSaveDir 'n64')" = "'$d'"; "(Get-RcLibraryDir 'n64')" = "'$roms'"
    "(Get-RcBackupDir 'N64')" = "'$bk'"; "(Get-RcHubFile 'N64SaveBridge.log')" = "'$d\log.txt'"; "(Get-RcHubFile 'N64SaveBridge.state.json')" = "'$d\state.json'"
    "(Get-RcHubFile 'N64SaveBridge.roms.json')" = "'$d\roms.json'"; "(Get-RcHubFile 'N64SaveBridge.pairs.json')" = "'$d\pairs.json'"; "(Get-RcHubFile 'N64SaveBridge.mempak.bin')" = "'$d\mempak.bin'" }
$r = Make-Runner 'bridges\hub\N64SaveBridge.ps1' $repl $d
$alpha = FakeRom 'ALPHA: TEST' 41; Put "$roms\Alpha (USA).z64" $alpha 600
$aDir = "$d\ALPHA; TEST-$(Pj64Md5 $alpha)"; New-Item -ItemType Directory $aDir | Out-Null
$e1 = Rand 0x1B8 42; Put "$aDir\ALPHA; TEST.eep" $e1 60; Run2 $r
Check "PC-only EEPROM (truncated, ':' in internal name) -> handheld .srm created" ((Test-Path "$d\Alpha (USA).srm") -and (Get-Item "$d\Alpha (USA).srm").Length -eq 0x48800)
Check "  .srm EEPROM = PC data, rest blank 0xFF" ((Md5Of (Region "$d\Alpha (USA).srm" 0 0x800)) -eq (Md5Of (Pad $e1 0x800 0xFF)))
$before = (Get-Item "$d\Alpha (USA).srm").LastWriteTime; Run $r
Check "  truncated PC file vs padded .srm counts as in sync -> nothing rewritten" ((Get-Item "$d\Alpha (USA).srm").LastWriteTime -eq $before)
$e2 = Rand 0x200 43; Put "$aDir\ALPHA; TEST.eep" $e2 30; Run $r
Check "PC saved new EEPROM progress -> .srm updated" ((Md5Of (Region "$d\Alpha (USA).srm" 0 0x800)) -eq (Md5Of (Pad $e2 0x800 0xFF)))
Put "$d\Alpha (USA).srm" (Srm @{ 0 = $e1 }) 1; Run $r
Check "handheld writes back the OLD EEPROM (newest time) -> rejected, current restored" ((Md5Of (Region "$d\Alpha (USA).srm" 0 0x800)) -eq (Md5Of (Pad $e2 0x800 0xFF)) -and (FH "$aDir\ALPHA; TEST.eep") -eq (Md5Of $e2))
$fmt = New-Object byte[] 0x8000; for ($i = 0x100; $i -lt 0x8000; $i += 2) { $fmt[$i + 1] = 3 }   # RetroArch's empty pak: 00 03 00 03...
Put "$d\Alpha (USA).srm" (Srm @{ 0 = (Pad $e2 0x800 0xFF); 0x800 = $fmt }) 25; Run2 $r
Check "empty pak formatted by RetroArch is not mistaken for a save" (-not (Test-Path "$aDir\ALPHA; TEST_Cont_1.mpk"))
$pak = New-Object byte[] 0x8000; $pak[0x300] = 0x4E; $pak[0x301] = 0x41; $pak[0x302] = 0x46; $pak[0x303] = 0x45; $pak[0x307] = 5; $pak[0x400] = 7
Put "$d\Alpha (USA).srm" (Srm @{ 0 = (Pad $e2 0x800 0xFF); 0x800 = $pak }) 20; Run2 $r
Check "controller pak note made on the handheld -> PC _Cont_1.mpk created" ((Test-Path "$aDir\ALPHA; TEST_Cont_1.mpk") -and (FH "$aDir\ALPHA; TEST_Cont_1.mpk") -eq (Md5Of $pak))
$beta = FakeRom 'BETA' 44; Put "$roms\Beta (Europe).z64" $beta 600
$sr = Rand 0x7F00 45; $srFull = Pad $sr 0x8000 0; Put "$d\Beta (Europe).srm" (Srm @{ 0x20800 = $srFull }) 25; Run2 $r
$bDir = "$d\BETA-$(Pj64Md5 $beta)"
Check "handheld-only SRAM -> PC folder + .sra created" ((Test-Path "$bDir\BETA.sra") -and (FH "$bDir\BETA.sra") -eq (Md5Of $srFull))
$before = (Get-Item "$d\Beta (Europe).srm").LastWriteTime; Put "$bDir\BETA.sra" $sr 5; Run $r
Check "  PC re-writes the same SRAM truncated -> treated as same save, .srm untouched" ((Get-Item "$d\Beta (Europe).srm").LastWriteTime -eq $before)
$alpha2 = $alpha.Clone(); $alpha2[0x1000] = $alpha2[0x1000] -bxor 0xFF; Put "$roms\Alpha (USA).z64" $alpha2 1; Run $r
$a2Dir = "$d\ALPHA; TEST-$(Pj64Md5 $alpha2)"
Check "ROM replaced (new MD5) -> PC saves carried into Project64's new folder" ((Test-Path "$a2Dir\ALPHA; TEST.eep") -and (FH "$a2Dir\ALPHA; TEST.eep") -eq (Md5Of $e2))
$gamma = FakeRom 'GAMMA' 46; Put "$roms\Gamma (Japan).z64" $gamma 600; Put "$roms\Gamma (Japan) (2).z64" $gamma 600
$gDir = "$d\GAMMA-$(Pj64Md5 $gamma)"; New-Item -ItemType Directory $gDir | Out-Null; $fl = Rand 0x1000 47; Put "$gDir\GAMMA.fla" $fl 60; Run2 $r
Check "identical ROM files share one PC folder -> only one .srm made" ((@(Get-ChildItem $d -Filter 'Gamma*.srm').Count -eq 1) -and (Md5Of (Region "$d\Gamma (Japan).srm" 0x28800 0x1000)) -eq (Md5Of $fl))
Put "$d\Orphan.srm" (Srm @{ 0 = (Rand 0x200 48) }) 60; Run2 $r
Check ".srm with no ROM in the library -> left alone" (-not (Get-ChildItem $d -Directory | Where-Object Name -like 'Orphan*'))
$delta = FakeRom 'DELTA' 49; Put "$roms\Delta (USA).z64" $delta 600
$dDir = "$d\DELTA-$(Pj64Md5 $delta)"; New-Item -ItemType Directory $dDir | Out-Null
$pcE = Rand 0x200 50; $hhE = Rand 0x200 51; Put "$dDir\DELTA.eep" $pcE 10; Put "$d\Delta (USA).srm" (Srm @{ 0 = $hhE }) 5; Run $r
Check "first sync, two different saves -> HELD: neither side overwritten" ((FH "$dDir\DELTA.eep") -eq (Md5Of $pcE) -and (Md5Of (Region "$d\Delta (USA).srm" 0 0x200)) -eq (Md5Of $hhE) -and (Held 'n64').Count -eq 1)
Check "  no conflict copy is put next to the save any more" (-not (Get-ChildItem $d -Filter '*sync-conflict*'))
Choose 'n64' "$dDir\DELTA.eep"; (Held 'n64') | Remove-Item; Run $r
Check "  user picks the PC save -> the handheld .srm gets it" ((Md5Of (Region "$d\Delta (USA).srm" 0 0x800)) -eq (Md5Of (Pad $pcE 0x800 0xFF)))
$pairs = Get-Content "$d\pairs.json" -Raw | ConvertFrom-Json
Check "dashboard pairs file maps PC folders to ROM names" ($pairs.(Split-Path $bDir -Leaf) -eq 'Beta (Europe)')

# ---------------- Phone (Dolphin GameCube saves and Azahar 3DS nudges, over ADB) ----------------
"Phone bridge"
$d = Join-Path $Root 'phone'; $hubGc = Join-Path $d 'hub-gc'; $hub3 = Join-Path $d 'hub-3ds'; $ph = Join-Path $d 'storage'
$gcP = Join-Path $ph 'Android\data\org.dolphinemu.dolphinemu\files\GC'; $az = Join-Path $ph 'Azahar\sdmc\Nintendo 3DS\x\y'
New-Item -ItemType Directory $hubGc, $hub3, $gcP, $az, (Join-Path $hub3 'Nintendo 3DS\x\y') -Force | Out-Null
$env:RC_FAKE_PHONE = $ph; $env:RC_FAKE_ADB_STATE = Join-Path $d 'adb-connected.txt'; Set-Content $env:RC_FAKE_ADB_STATE '127.0.0.1:5555'
$listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0); $listener.Start(); $lport = $listener.LocalEndpoint.Port
$stFake = @"
function Fake-St(`$method, `$path, `$key) {
    Add-Content '$d\syncthing-calls.txt' "`$method `$path"
    if (`$path -eq '/rest/config/folders') { return @([pscustomobject]@{ id = 'gc-dolphin' }) }
    if (`$path -like '/rest/db/status*') { return [pscustomobject]@{ state = 'error' } }
    if (`$path -eq '/rest/system/connections') {
        `$c = [pscustomobject]@{}; `$c | Add-Member 'PHONEP2-PHONEP3-PHONEP4-PHONEP5-PHONEP6-PHONEP7-PHONEPA-PHONEPB' ([pscustomobject]@{ connected = `$true; address = '127.0.0.1:22000' })
        return [pscustomobject]@{ connections = `$c } }
}
"@
$repl = Common $d; $repl += @{
    "`$ErrorActionPreference = 'Continue'" = "`$ErrorActionPreference = 'Continue'`r`n$stFake"
    "Get-RcHubDir" = "'$d'"; '"$Root\platform-tools\adb.exe"' = "'$Repo\tests\fake-adb.ps1'"
    "Get-RcSaveDir 'gc'" = "'$hubGc'"; "Get-RcSaveDir '3ds'" = "'$hub3'"
    '$script:StKey = Get-RcStKey' = "`$script:StKey = 'test-key'"
    '$Phone     = Get-RcAdbPhone' = "`$Phone = [pscustomobject]@{ Syncthing = 'PHONEP2-PHONEP3-PHONEP4-PHONEP5-PHONEP6-PHONEP7-PHONEPA-PHONEPB'; Serial = '0a1b2c3d' }"
    'Invoke-RestMethod -Uri "$(Get-RcStUrl)$path" -Method $method -Headers @{ ''X-API-Key'' = (Get-StKey) }' = 'Fake-St $method $path (Get-StKey)'
    'Start-Sleep 60' = ''; '(Find-OpenPorts $ip 32768 60999)' = "(Find-OpenPorts `$ip $($lport - 3) $($lport + 3))" }
$r = Make-Runner 'bridges\hub\DolphinPhoneBridge.ps1' $repl $d
function PhoneFile($rel, [byte[]]$b, [int]$minsAgo) { $p = Join-Path $gcP $rel; New-Item -ItemType Directory (Split-Path $p) -Force | Out-Null; Put $p $b $minsAgo; $p }
function HubFile($rel, [byte[]]$b, [int]$minsAgo) { $p = Join-Path $hubGc $rel; New-Item -ItemType Directory (Split-Path $p) -Force | Out-Null; Put $p $b $minsAgo; $p }
$m1 = Rand 8192 71; $m2 = Rand 8192 72; $m3 = Rand 8192 73; $m4 = Rand 8192 74; $sram = Rand 64 75
$pMk = PhoneFile 'USA\Card A\01-GM4E-MarioKart.gci' $m1 30; $hTw = HubFile 'USA\Card A\01-GZLE-WindWaker.gci' $m2 30
$pXd = PhoneFile 'USA\Card A\01-GXXE-XD.gci' $m3 30; $hXd = HubFile 'USA\Card A\01-GXXE-XD.gci' $m4 20
PhoneFile 'SRAM.raw' $sram 30 | Out-Null
Run $r
Check "first run: a save only on the phone goes to the cloud, one only in the cloud goes to the phone" (
    (FH (Join-Path $hubGc 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m1) -and (FH (Join-Path $gcP 'USA\Card A\01-GZLE-WindWaker.gci')) -eq (Md5Of $m2))
$xdOffer = @(Get-ChildItem (Join-Path $hubGc 'USA\Card A') -Filter '01-GXXE-XD.sync-conflict-*-DOLPHIN.gci')
Check "  where both differ on the first meeting, neither wins by time: both kept, the phone's beside the cloud's as a conflict copy to choose from" (
    (FH (Join-Path $gcP 'USA\Card A\01-GXXE-XD.gci')) -eq (Md5Of $m3) -and (FH $hXd) -eq (Md5Of $m4) -and $xdOffer.Count -eq 1 -and (FH $xdOffer[0].FullName) -eq (Md5Of $m3))
Run $r
Check "    while the choice waits, nothing changes and no second copy is made" (
    (FH (Join-Path $gcP 'USA\Card A\01-GXXE-XD.gci')) -eq (Md5Of $m3) -and @(Get-ChildItem (Join-Path $hubGc 'USA\Card A') -Filter '01-GXXE-XD.sync-conflict-*').Count -eq 1)
Remove-Item -LiteralPath $xdOffer[0].FullName; Run $r   # the dashboard: keep the cloud's (the conflict copy goes)
Check "    the cloud's chosen: it goes to the phone, the phone's kept in .stversions first" (
    (FH (Join-Path $gcP 'USA\Card A\01-GXXE-XD.gci')) -eq (Md5Of $m4) -and @(Get-ChildItem (Join-Path $hubGc '.stversions') -Recurse -Filter '*-phone.gci').Count -eq 1)
Check "  the phone's console settings (SRAM.raw) are left alone" (-not (Test-Path (Join-Path $hubGc 'SRAM.raw')))
$state = Get-Content "$d\dolphin-bridge.state.json" -Raw | ConvertFrom-Json
Check "  the dashboard is told what the phone holds" ($state.initialDone -and $state.phone.files.'USA/Card A/01-GM4E-MarioKart.gci' -eq 'current')
Check "  Syncthing's errored folders are rescanned (power-cut watchdog)" (Select-String -Path "$d\dolphin-bridge.log" -Pattern 'watchdog: rescanned errored folder gc-dolphin' -Quiet)
$m5 = Rand 8192 76; PhoneFile 'USA\Card A\01-GM4E-MarioKart.gci' $m5 5 | Out-Null; Run $r
Check "a new save on the phone goes to the cloud; the cloud copy it replaced is kept" (
    (FH (Join-Path $hubGc 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m5) -and @(Get-ChildItem (Join-Path $hubGc '.stversions') -Recurse -Filter '01-GM4E-MarioKart*').Count -ge 1)
$env:RC_FAKE_GAME_OPEN = '1'; $m6 = Rand 8192 77; HubFile 'USA\Card A\01-GZLE-WindWaker.gci' $m6 1 | Out-Null; Run $r
$state = Get-Content "$d\dolphin-bridge.state.json" -Raw | ConvertFrom-Json
Check "while a game is open on the phone, a newer cloud save waits (shown as behind), nothing overwritten" (
    (FH (Join-Path $gcP 'USA\Card A\01-GZLE-WindWaker.gci')) -eq (Md5Of $m2) -and $state.phone.files.'USA/Card A/01-GZLE-WindWaker.gci' -eq 'behind')
Remove-Item Env:\RC_FAKE_GAME_OPEN; Run $r
Check "  once the game's closed it goes over" ((FH (Join-Path $gcP 'USA\Card A\01-GZLE-WindWaker.gci')) -eq (Md5Of $m6))
[IO.File]::WriteAllBytes("$d\dolphin-bridge.state.json", (New-Object byte[] 2048)); Run $r   # what NTFS can leave after a power cut
Check "a damaged state file: carried on from its .bak copy (not a first-run merge again)" (
    (Select-String -Path "$d\dolphin-bridge.log" -Pattern 'state file was damaged: carried on' -Quiet) -and
    @(Select-String -Path "$d\dolphin-bridge.log" -Pattern 'bridge started')[-1].Line -match 'initialDone=True')
$m7 = Rand 8192 81; $m8 = Rand 8192 82
PhoneFile 'USA\Card A\01-GM4E-MarioKart.gci' $m7 3 | Out-Null; HubFile 'USA\Card A\01-GM4E-MarioKart.gci' $m8 2 | Out-Null; Run $r
$mkOffer = @(Get-ChildItem (Join-Path $hubGc 'USA\Card A') -Filter '01-GM4E-MarioKart.sync-conflict-*-DOLPHIN.gci')
Check "both the phone and the cloud changed a save since they matched: neither is overwritten (no 'newest wins'), the phone's offered to choose" (
    (FH (Join-Path $gcP 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m7) -and (FH (Join-Path $hubGc 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m8) -and
    $mkOffer.Count -eq 1 -and (Select-String -Path "$d\dolphin-bridge.log" -Pattern 'different saves of USA/Card A/01-GM4E-MarioKart.gci' -Quiet))
Move-Item -LiteralPath $mkOffer[0].FullName (Join-Path $hubGc 'USA\Card A\01-GM4E-MarioKart.gci') -Force; Run $r   # the dashboard: keep the phone's
Check "  the phone's chosen: both sides now hold it, nothing else copied" (
    (FH (Join-Path $gcP 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m7) -and (FH (Join-Path $hubGc 'USA\Card A\01-GM4E-MarioKart.gci')) -eq (Md5Of $m7) -and
    -not @(Get-ChildItem (Join-Path $hubGc 'USA\Card A') -Filter '*.sync-conflict-*').Count)
# the hub not answering (it boots after the hub, a share drops): the cloud copy looks empty, which must never
# read as "every save was deleted in the cloud"
$phoneBefore = @(Get-ChildItem $gcP -Recurse -File | ForEach-Object { "$($_.Name)=$(FH $_.FullName)" }) -join ';'
Rename-Item $hubGc "$hubGc-away"; Run $r; Run $r
$phoneAfter = @(Get-ChildItem $gcP -Recurse -File | ForEach-Object { "$($_.Name)=$(FH $_.FullName)" }) -join ';'
Rename-Item "$hubGc-away" $hubGc
Check "the hub folder can't be read: nothing on the phone is removed or changed, and it says so" (
    $phoneAfter -eq $phoneBefore -and (Select-String -Path "$d\dolphin-bridge.log" -Pattern "can't read the GameCube saves on the hub" -Quiet))
Remove-Item -LiteralPath (Join-Path $hubGc 'USA\Card A\01-GZLE-WindWaker.gci'); Run $r
Check "a save that looks deleted in the cloud is left on the phone on the first pass (it must still be gone next time)" (
    Test-Path (Join-Path $gcP 'USA\Card A\01-GZLE-WindWaker.gci'))
Run $r
Check "  still deleted on the next pass (and unchanged on the phone): removed from the phone too, not uploaded again" (
    -not (Test-Path (Join-Path $gcP 'USA\Card A\01-GZLE-WindWaker.gci')) -and -not (Test-Path (Join-Path $hubGc 'USA\Card A\01-GZLE-WindWaker.gci')))
Check "  a copy was kept in .stversions first" (@(Get-ChildItem (Join-Path $hubGc '.stversions') -Recurse -Filter '01-GZLE-WindWaker*-phone.gci').Count -ge 1)
# a transfer cut short (Wi-Fi dropping mid-copy) never counts as done
$fz = Rand 8192 83; HubFile 'USA\Card A\01-GFZE-FZero.gci' $fz 5 | Out-Null
$env:RC_FAKE_PUSH_FAIL = '1'; Run $r; Remove-Item Env:\RC_FAKE_PUSH_FAIL
$state = Get-Content "$d\dolphin-bridge.state.json" -Raw | ConvertFrom-Json
Check "a push to the phone that didn't arrive whole: not recorded as done, shown as behind" (
    -not (Test-Path (Join-Path $gcP 'USA\Card A\01-GFZE-FZero.gci')) -and -not $state.hashes.'USA/Card A/01-GFZE-FZero.gci' -and
    (Select-String -Path "$d\dolphin-bridge.log" -Pattern "push didn't arrive whole: USA/Card A/01-GFZE-FZero.gci" -Quiet))
Run $r
Check "  the next pass sends it again" ((FH (Join-Path $gcP 'USA\Card A\01-GFZE-FZero.gci')) -eq (Md5Of $fz))
$pk = Rand 8192 84; PhoneFile 'USA\Card A\01-GPIE-Pikmin.gci' $pk 2 | Out-Null
$env:RC_FAKE_PULL_SHORT = '1'; Run $r; Remove-Item Env:\RC_FAKE_PULL_SHORT
Check "a pull from the phone that came back cut short never reaches the cloud" (
    -not (Test-Path (Join-Path $hubGc 'USA\Card A\01-GPIE-Pikmin.gci')) -and (Select-String -Path "$d\dolphin-bridge.log" -Pattern 'came back different' -Quiet))
Run $r
Check "  the next pass brings it over whole, and leaves no temporary file on the hub" (
    (FH (Join-Path $hubGc 'USA\Card A\01-GPIE-Pikmin.gci')) -eq (Md5Of $pk) -and -not (Get-ChildItem $hubGc -Recurse -Filter '*.bridge-tmp'))
$t3 = (Get-Date).AddMinutes(-30); $p3 = Join-Path $az 'main'; $n3 = Join-Path $hub3 'Nintendo 3DS\x\y\main'
Put $p3 (Rand 512 78) 30; Put $n3 (Rand 512 79) 30; (Get-Item $p3).LastWriteTime = $t3; (Get-Item $n3).LastWriteTime = $t3
Run $r
Check "3DS: a phone save changed without a new file time gets one, so the phone's Syncthing sends it" (
    (Get-Item $p3).LastWriteTime -gt $t3.AddMinutes(1) -and (Select-String -Path "$d\dolphin-bridge.log" -Pattern 'nudged Syncthing' -Quiet))
Set-Content $env:RC_FAKE_ADB_STATE ''; $env:RC_FAKE_ADB_LISTEN = "$lport"; Run $r
Check "reconnecting: when the remembered port is stale, Wireless debugging's port is found by probing" (
    (Select-String -Path "$d\dolphin-bridge.log" -Pattern "found wireless debugging on port $lport" -Quiet) -and (Get-Content $env:RC_FAKE_ADB_STATE) -contains "127.0.0.1:$lport")
$listener.Stop(); Remove-Item Env:\RC_FAKE_ADB_LISTEN
# another phone that ADB reaches (paired with this PC before) must never get the admin's GameCube saves, nor give its own
function HubSums { @(Get-ChildItem $hubGc -Recurse -File | Where-Object { $_.FullName -notlike '*\.stversions\*' } | Sort-Object FullName | ForEach-Object { "$($_.Name)=$(FH $_.FullName)" }) -join ';' }
$m7 = Rand 8192 80; HubFile 'USA\Card A\01-GALE-Melee.gci' $m7 1 | Out-Null
$o1 = Rand 8192 81; PhoneFile 'USA\Card A\01-GSAE-Sunshine.gci' $o1 1 | Out-Null
$hubBefore = HubSums
$env:RC_FAKE_SERIAL = 'ffff0000'; Run $r
Check "a phone that isn't the admin's (another serial) is refused: no cloud save goes to it, none of its saves comes in" (
    -not (Test-Path (Join-Path $gcP 'USA\Card A\01-GALE-Melee.gci')) -and (HubSums) -eq $hubBefore -and
    (Select-String -Path "$d\dolphin-bridge.log" -Pattern "isn't the admin's phone" -Quiet))
Remove-Item Env:\RC_FAKE_SERIAL; Run $r
Check "  the admin's own phone (its serial) syncs again" ((FH (Join-Path $gcP 'USA\Card A\01-GALE-Melee.gci')) -eq (Md5Of $m7))
Remove-Item Env:\RC_FAKE_PHONE, Env:\RC_FAKE_ADB_STATE

"Everyone's saves (another person's folders, from the dashboard's list)"
$base = Join-Path $Root 'pp\CloudSaves'; $mine = Join-Path $base 'GBC'; $bk = Join-Path $base '_backups\GBC'
$rly = Join-Path $Root 'pp\CloudSaves-Users\riley'; $theirs = Join-Path $rly 'GBC'
New-Item -ItemType Directory $mine, $theirs, (Join-Path $base 'dashboard\data') -Force | Out-Null
$repl = Common $base; $repl["(Get-RcSaveDir 'gbc')"] = "'$mine'"; $repl["(Get-RcBackupDir 'GBC')"] = "'$bk'"
$repl["(Get-RcHubFile 'GbcSaveBridge.log')"] = "'$base\log.txt'"; $repl["(Get-RcHubFile 'GbcSaveBridge.state.json')"] = "'$base\state.json'"
[IO.File]::WriteAllText((Join-Path $base 'dashboard\data\spaces.json'), (@{ spaces = @(@{ id = 'riley'; root = $rly; suffix = '@riley' }, @{ id = '..\evil'; root = (Join-Path $Root 'evil-root') }) } | ConvertTo-Json -Depth 4))
$r = Make-Runner 'bridges\hub\GbcSaveBridge.ps1' $repl $base
$m1 = Rand 32768 71; $d1 = Rand 32768 72; $d2 = Rand 32768 73; $d3 = Rand 32768 74; $d4 = Rand 32768 75
Put "$mine\Mine.srm" $m1 60; Put "$theirs\Theirs.srm" $d1 60; Run2 $r
Check "the admin's save is paired in the admin's folder, as before" ((FH "$mine\Mine.sav") -eq (Md5Of $m1) -and -not (Test-Path "$theirs\Mine.sav"))
Check "  another person's save is paired in their own folder, never the admin's" ((FH "$theirs\Theirs.sav") -eq (Md5Of $d1) -and -not (Test-Path "$mine\Theirs.sav"))
$st = Get-Content "$base\state.json" -Raw | ConvertFrom-Json
Check "  the admin's pairs keep their names; theirs are remembered under their id" ($st.PSObject.Properties.Name -contains 'Mine' -and $st.PSObject.Properties.Name -contains 'riley|Theirs')
Check "  a name in the list that isn't a plain id is ignored" (-not (Test-Path (Join-Path $Root 'evil-root')))
Put "$theirs\Theirs.sav" $d2 50; Run $r
Check "  their newer save is copied to its twin, the old one backed up in their own backups" ((FH "$theirs\Theirs.srm") -eq (Md5Of $d2) -and (Backups (Join-Path $rly '_backups\GBC') 'Theirs~*') -ge 1 -and (Backups $bk 'Theirs~*') -eq 0)
Put "$theirs\Theirs.sav" $d3 40; Put "$theirs\Theirs.srm" $d4 40; Run $r
Check "  their conflicts are held in their own area, not the admin's" (@(Get-ChildItem (Join-Path $rly '_conflicts\held') -Filter 'gbc-*.json' -EA SilentlyContinue).Count -eq 1 -and -not (Test-Path (Join-Path $base '_conflicts\held')))

"RcSettings: where the bridges find the hub's settings"
# A made-up hub: the defaults (config.json) with its own answers (data\hub-config.json) on top, read the way every bridge reads them
$sd = Join-Path $Root 'settings'; New-Item -ItemType Directory "$sd\dashboard\data" -Force | Out-Null
[IO.File]::WriteAllText("$sd\dashboard\config.json", '{"port": 8790, "nasRoot": "", "syncthing": {"url": "http://127.0.0.1:8384/", "configXml": ""},
  "library": {"root": "", "systems": [{"id": "n64", "folder": "Nintendo 64"}, {"id": "ps1", "folder": "PlayStation"}]},
  "platforms": [{"id": "nds", "nasFolder": "DS (melonDS)"}, {"id": "gb"}]}')
$stxml = Join-Path $sd 'config.xml'; [IO.File]::WriteAllText($stxml, '<configuration><gui><apikey>abc123</apikey></gui></configuration>')
[IO.File]::WriteAllText("$sd\dashboard\data\hub-config.json", ('{"port": 9100, "nasRoot": "D:/Saves", "syncthing": {"configXml": "' + $stxml.Replace('\', '/') + '"},
  "library": {"root": "D:/Games"}, "libraryFolders": {"ps1": "PSX"}, "adbPhone": {"device": "PHONEP2-X", "serial": "0a1b2c3d"}}'))
Copy-Item (Join-Path $Repo 'bridges\lib\RcSettings.ps1') $sd
$probe = Join-Path $sd 'probe.ps1'
$lines = @()
if ($env:RC_PS_COVERAGE) {   # the same record of which functions ran as the bridges' runners keep
    $rc = Get-Content (Join-Path $Repo 'bridges\lib\RcSettings.ps1') -Raw
    $lines += @(foreach ($m in [regex]::Matches($rc, '(?m)^\s*function\s+([\w-]+)')) {
        "Set-PSBreakpoint -Command '$($m.Groups[1].Value)' -Action { [IO.File]::AppendAllText(`$env:RC_PS_COVERAGE, 'RcSettings.ps1|$($m.Groups[1].Value)' + [Environment]::NewLine) } | Out-Null" })
}
$lines += @'
. (Join-Path $PSScriptRoot 'RcSettings.ps1')
$out = [ordered]@{ saves = Get-RcSavesRoot; ds = Get-RcSaveDir 'nds'; bk = Get-RcBackupDir 'DS'; n64 = Get-RcLibraryDir 'n64'; ps1 = Get-RcLibraryDir 'ps1'
    none = Get-RcLibraryDir 'snes'; hub = Get-RcHubDir; log = Get-RcHubFile 'x.log'; url = Get-RcDashboardUrl; st = Get-RcStUrl; key = Get-RcStKey
    phone = (Get-RcAdbPhone).Serial; phoneId = (Get-RcAdbPhone).Syncthing; lock = Get-RcLockName 'ds' }
try { Get-RcSaveDir 'gb' | Out-Null; $out.noName = 'no error' } catch { $out.noName = "$_" }
$out | ConvertTo-Json -Compress
'@
Set-Content $probe ($lines -join "`r`n") -Encoding UTF8
$env:RC_DASHBOARD_DIR = "$sd\dashboard"; $env:RC_HUB_DIR = $sd; $hubEnv = $env:RC_HUB_CONFIG; $env:RC_HUB_CONFIG = ''
$j = (powershell -NoProfile -ExecutionPolicy Bypass -File $probe) -join '' | ConvertFrom-Json
Remove-Item Env:\RC_DASHBOARD_DIR, Env:\RC_HUB_DIR; $env:RC_HUB_CONFIG = $hubEnv
Check "the saves folder and a console's save folder, from the hub's answers over the defaults" ($j.saves -eq 'D:\Saves' -and $j.ds -eq 'D:\Saves\DS (melonDS)')
Check "  backups beside the saves unless the hub says otherwise" ($j.bk -eq 'D:\Saves\_backups\DS')
Check "  a console's games in the library, by the library's own folder name where the wizard found one" ($j.n64 -eq 'D:\Games\Nintendo 64' -and $j.ps1 -eq 'D:\Games\PSX' -and -not $j.none)
Check "  the bridge's own files beside it, the dashboard on the hub's port, Syncthing's address and key" ($j.hub -eq $sd -and $j.log -eq "$sd\x.log" -and $j.url -eq 'http://127.0.0.1:9100' -and $j.st -eq 'http://127.0.0.1:8384' -and $j.key -eq 'abc123')
Check "  the admin's phone for the phone bridge" ($j.phone -eq '0a1b2c3d' -and $j.phoneId -eq 'PHONEP2-X')
Check "  each bridge's one-copy lock is named after the bridge and this hub's folder" ($j.lock -like 'Global\RetroCloud-bridge-ds-????????')
Check "  a console with no save folder name says so instead of guessing" ($j.noName -match 'nasFolder')
[IO.File]::WriteAllText("$sd\dashboard\data\hub-config.json", '{}')
$env:RC_DASHBOARD_DIR = "$sd\dashboard"; $env:RC_HUB_CONFIG = ''
$early = (powershell -NoProfile -ExecutionPolicy Bypass -Command ". '$sd\RcSettings.ps1'; try { Get-RcSavesRoot } catch { `"`$_`" }; if (-not (Get-RcStKey)) { 'no key' }; (Get-RcAdbPhone).Serial") -join '|'
Remove-Item Env:\RC_DASHBOARD_DIR; $env:RC_HUB_CONFIG = $hubEnv
Check "  before the wizard has run: no saves folder (it says to run Setup), no Syncthing key, no phone" ($early -match 'run the setup wizard' -and $early -match 'no key')

"parse check"
foreach ($f in 'bridges\lib\BridgeCore.ps1', 'bridges\lib\RcSettings.ps1', 'bridges\hub\DsSaveBridge.ps1', 'bridges\hub\GbcSaveBridge.ps1', 'bridges\hub\GbSaveBridge.ps1', 'bridges\hub\Ps1SaveBridge.ps1', 'bridges\hub\DolphinPhoneBridge.ps1', 'bridges\hub\GbaSaveBridge.ps1', 'bridges\hub\N64SaveBridge.ps1') {
    $e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $Repo $f), [ref]$null, [ref]$e)
    Check "$f parses" ($e.Count -eq 0)
}
"RESULT: $fail failure(s)"
exit $fail
