# Retro Cloud Steam setup: the PowerShell half of the .bat on the dashboard's Toolbox, one file for every Windows PC.
# The dashboard fills in the placeholders below (the consoles, the helper's files) when it makes the download. Which PC
# this is comes from the Retro Cloud ROMs folder picked: the hub keeps a note of whose it is inside it
# (.retrocloud-steam\device.json). Run it again any time: it opens with the answers from last time.
#
# It asks (nothing is searched for): the Steam folder and account, the Retro Cloud ROMs folder, and the emulator for each
# console ("I don't have this" skips one). It fetches Python's official portable build once (checked against its known
# SHA-256), puts the helper in %LOCALAPPDATA%\RetroCloudSteam, and starts it now and at each login.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()

$Device = $null       # from the ROMs folder's note (below), when the answers are checked
$DeviceName = 'this PC'
$Systems = '@@SYSTEMS@@' | ConvertFrom-Json
$PyUrl = '@@PYURL@@'
$PySha = '@@PYSHA@@'
$Files = '@@FILES@@' | ConvertFrom-Json

$RcHome = Join-Path $env:LOCALAPPDATA 'RetroCloudSteam'
$App = Join-Path $RcHome 'app'
$PyDir = Join-Path $RcHome 'python'
$ConfigPath = Join-Path $RcHome 'config.json'
$Startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'Retro Cloud Steam.lnk'
# For checking it on the hub's side only: answer from last time's settings without the window, use a Python zip
# that's already here, and don't start anything.
$Auto = $env:RC_STEAM_AUTOSAVE -eq '1'

function Say($text, $icon = 'Information') {
    if ($Auto) { Write-Output $text; return }
    [void][Windows.Forms.MessageBox]::Show($text, 'Retro Cloud Steam', 'OK', $icon)
}

function Stop-Helper {
    # never in the middle of adding a game (Steam would be left closed): wait for it to finish, up to two minutes
    $busy = Join-Path $RcHome 'busy'
    for ($i = 0; $i -lt 120 -and (Test-Path -LiteralPath $busy); $i++) { Start-Sleep -Seconds 1 }
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*RetroCloudSteam*steam_helper.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Steam-Accounts($steam) {
    # Steam's accounts on this PC: the folders in userdata, named by each account's persona name where Steam wrote it
    $out = @()
    $ud = Join-Path $steam 'userdata'
    if (Test-Path -LiteralPath $ud) {
        foreach ($d in Get-ChildItem -LiteralPath $ud -Directory | Where-Object { $_.Name -match '^\d+$' -and $_.Name -ne '0' }) {
            $name = $d.Name
            $lc = Join-Path $d.FullName 'config\localconfig.vdf'
            if (Test-Path -LiteralPath $lc) {
                $m = [regex]::Match([IO.File]::ReadAllText($lc), '"PersonaName"\s+"([^"]*)"')
                if ($m.Success) { $name = "$($m.Groups[1].Value) ($($d.Name))" }
            }
            $out += [pscustomobject]@{ Id = $d.Name; Label = $name }
        }
    }
    return ,$out
}

try {
    $old = $null
    if (Test-Path -LiteralPath $ConfigPath) { $old = [IO.File]::ReadAllText($ConfigPath) | ConvertFrom-Json }

    # ---------------------------------------------------------------- the questions
    $form = New-Object Windows.Forms.Form
    $form.Text = 'Retro Cloud Steam'
    $form.Size = New-Object Drawing.Size(860, 760)
    $form.StartPosition = 'CenterScreen'
    $form.Font = New-Object Drawing.Font('Segoe UI', 9.5)
    $form.AutoScroll = $true

    $y = 12
    function Add-Label($text, $x, $yy, $w, $bold = $false, $grey = $false) {
        $l = New-Object Windows.Forms.Label
        $l.Text = $text; $l.Location = New-Object Drawing.Point($x, $yy); $l.Size = New-Object Drawing.Size($w, 22)
        if ($bold) { $l.Font = New-Object Drawing.Font('Segoe UI', 9.5, [Drawing.FontStyle]::Bold) }
        if ($grey) { $l.ForeColor = [Drawing.Color]::DimGray }
        $form.Controls.Add($l); return $l
    }
    function Add-Box($text, $x, $yy, $w) {
        $b = New-Object Windows.Forms.TextBox
        $b.Text = $text; $b.Location = New-Object Drawing.Point($x, $yy); $b.Size = New-Object Drawing.Size($w, 24)
        $form.Controls.Add($b); return $b
    }
    function Add-Button($text, $x, $yy, $w) {
        $b = New-Object Windows.Forms.Button
        $b.Text = $text; $b.Location = New-Object Drawing.Point($x, $yy); $b.Size = New-Object Drawing.Size($w, 27)
        $form.Controls.Add($b); return $b
    }

    $intro = Add-Label "Add to Steam on Retro Cloud will add games to Steam on this PC, with their artwork. Tell it where things are:" 12 $y 800
    $y += 32

    # Steam
    [void](Add-Label 'Steam folder' 12 $y 200 $true)
    $y += 22
    $steamDefault = 'C:\Program Files (x86)\Steam'
    try { $reg = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction Stop).SteamPath; if ($reg) { $steamDefault = $reg.Replace('/', '\') } } catch { }
    $steamBox = Add-Box ($(if ($old -and $old.steam) { $old.steam } else { $steamDefault })) 12 $y 680
    $steamBrowse = Add-Button 'Browse...' 700 ($y - 1) 110
    $y += 32
    [void](Add-Label 'Steam account' 12 $y 200 $true)
    $y += 22
    $acct = New-Object Windows.Forms.ComboBox
    $acct.DropDownStyle = 'DropDownList'; $acct.Location = New-Object Drawing.Point(12, $y); $acct.Size = New-Object Drawing.Size(400, 24)
    $acct.DisplayMember = 'Label'
    $form.Controls.Add($acct)
    function Fill-Accounts {
        $acct.Items.Clear()
        foreach ($a in (Steam-Accounts $steamBox.Text)) { [void]$acct.Items.Add($a) }
        $want = if ($old) { [string]$old.user } else { '' }
        $pick = 0
        for ($i = 0; $i -lt $acct.Items.Count; $i++) { if ($acct.Items[$i].Id -eq $want) { $pick = $i } }
        if ($acct.Items.Count) { $acct.SelectedIndex = $pick }
    }
    Fill-Accounts
    $steamBox.Add_Leave({ Fill-Accounts })
    $steamBrowse.Add_Click({
        $d = New-Object Windows.Forms.FolderBrowserDialog
        $d.Description = 'The folder Steam is installed in (it has steam.exe in it)'
        if ($d.ShowDialog() -eq 'OK') { $steamBox.Text = $d.SelectedPath; Fill-Accounts }
    })
    $y += 34

    # the ROMs folder
    [void](Add-Label 'Retro Cloud ROMs folder' 12 $y 300 $true)
    $y += 22
    $romsBox = Add-Box ($(if ($old -and $old.roms) { $old.roms } else { Join-Path $env:USERPROFILE 'Retro Cloud ROMs' })) 12 $y 680
    $romsBrowse = Add-Button 'Browse...' 700 ($y - 1) 110
    $romsBrowse.Add_Click({
        $d = New-Object Windows.Forms.FolderBrowserDialog
        $d.Description = 'Your Retro Cloud ROMs folder: where games sent to this PC arrive (it has GBA, NDS... folders inside)'
        if ($d.ShowDialog() -eq 'OK') { $romsBox.Text = $d.SelectedPath }
    })
    $y += 26
    [void](Add-Label 'Where games you send this PC from Retro Cloud arrive (it has a folder per console inside).' 12 $y 800 $false $true)
    $y += 34

    # the emulators
    [void](Add-Label 'Emulators' 12 $y 300 $true)
    $y += 22
    $help = Add-Label 'For each console: the emulator program (.exe) and its options ({rom} is where the game goes). Tick "I don''t have this" to skip one; run this again later to add it.' 12 $y 800 $false $true
    $help.Height = 40
    $y += 44
    [void](Add-Label 'Program' 170 $y 300 $false $true)
    [void](Add-Label 'Options' 530 $y 150 $false $true)
    $y += 20
    $rows = @()
    foreach ($s in $Systems) {
        $prev = $null
        if ($old -and $old.emulators -and ($old.emulators.PSObject.Properties.Name -contains $s.id)) { $prev = $old.emulators.($s.id) }
        $lab = Add-Label $s.name 12 ($y + 3) 155
        if ($s.suggest) { $lab.Text = "$($s.name)"; $tip = New-Object Windows.Forms.ToolTip; $tip.SetToolTip($lab, "Suggested: $($s.suggest)") }
        $exe = Add-Box ($(if ($prev) { $prev.exe } else { '' })) 170 $y 270
        $br = Add-Button '...' 444 ($y - 1) 32
        $launch = Add-Box ($(if ($prev -and $prev.launch) { $prev.launch } else { $s.launch })) 482 $y 200
        $none = New-Object Windows.Forms.CheckBox
        $none.Text = "I don't have this"; $none.Location = New-Object Drawing.Point(692, ($y + 1)); $none.Size = New-Object Drawing.Size(140, 24)
        $none.Checked = -not ($prev -and $prev.exe)
        $form.Controls.Add($none)
        if ($s.suggest) {
            $hint = Add-Label ("e.g. " + ($s.suggest -split ' or ')[0]) 12 ($y + 22) 155 $false $true
            $hint.Font = New-Object Drawing.Font('Segoe UI', 8)
        }
        $row = [pscustomobject]@{ Sys = $s; Exe = $exe; Launch = $launch; None = $none }
        $br.Tag = $row
        $br.Add_Click({
            $r = $this.Tag
            $d = New-Object Windows.Forms.OpenFileDialog
            $d.Filter = 'Programs (*.exe)|*.exe'; $d.Title = "The emulator for $($r.Sys.name)"
            if ($d.ShowDialog() -eq 'OK') { $r.Exe.Text = $d.FileName; $r.None.Checked = $false }
        })
        $exe.Tag = $row
        $exe.Add_TextChanged({ if ($this.Text.Trim()) { $this.Tag.None.Checked = $false } })
        $rows += $row
        $y += 44
    }

    $y += 6
    $save = Add-Button 'Save and start' 560 $y 140
    $cancel = Add-Button 'Cancel' 710 $y 100
    if (Test-Path -LiteralPath $ConfigPath) { $remove = Add-Button 'Remove it from this PC' 12 $y 200 }
    $form.AcceptButton = $save
    $form.Add_Shown({ $save.Focus() })
    $form.CancelButton = $cancel
    $script:choice = $null
    $save.Add_Click({ $script:choice = 'save'; $form.Close() })
    $cancel.Add_Click({ $form.Close() })
    if ($remove) { $remove.Add_Click({ $script:choice = 'remove'; $form.Close() }) }

    while ($true) {
        $script:choice = $null
        if ($Auto) { $script:choice = 'save' } else { [void]$form.ShowDialog() }
        if (-not $script:choice) { exit 0 }
        if ($script:choice -eq 'remove') {
            Stop-Helper
            Remove-Item -LiteralPath $Startup -Force -ErrorAction SilentlyContinue
            if ($old -and $old.roms) { Remove-Item -LiteralPath (Join-Path $old.roms '.retrocloud-steam\results\status.json') -Force -ErrorAction SilentlyContinue }
            Remove-Item -LiteralPath $RcHome -Recurse -Force -ErrorAction SilentlyContinue
            Say 'Removed. Add to Steam is off for this PC (games already in Steam stay there).'
            exit 0
        }
        # check the answers
        $problems = @()
        $steam = $steamBox.Text.Trim().TrimEnd('\')
        if (-not (Test-Path -LiteralPath (Join-Path $steam 'steam.exe'))) { $problems += "There's no steam.exe in the Steam folder." }
        elseif (-not $acct.SelectedItem) { $problems += "No Steam account found in that folder: sign in to Steam on this PC once, then run this again." }
        $roms = $romsBox.Text.Trim().TrimEnd('\')
        $mark = Join-Path $roms '.retrocloud-steam\device.json'
        if (-not (Test-Path -LiteralPath $roms)) { $problems += "The Retro Cloud ROMs folder isn't there." }
        elseif (Test-Path -LiteralPath $mark) {
            # whose PC this is: the hub's note inside the folder
            $note = [IO.File]::ReadAllText($mark) | ConvertFrom-Json
            $Device = [string]$note.device
            $DeviceName = if ($note.name) { [string]$note.name } else { $Device }
            if (-not $Device) { $problems += "That ROMs folder's Retro Cloud note is empty. Wait a minute for Syncthing, then try again." }
        }
        elseif (-not (Test-Path -LiteralPath (Join-Path $roms '.stfolder'))) { $problems += "That doesn't look like your Retro Cloud ROMs folder (Syncthing hasn't set it up)." }
        else { $problems += "That ROMs folder hasn't got its Retro Cloud note yet (.retrocloud-steam\device.json). If this PC was just added, wait a minute for Syncthing to bring it, then try again." }
        $emus = [ordered]@{}
        foreach ($r in $rows) {
            if ($r.None.Checked) { $emus[$r.Sys.id] = $null; continue }
            $e = $r.Exe.Text.Trim().Trim('"')
            if (-not $e) { $emus[$r.Sys.id] = $null; continue }
            if (-not ($e -like '*.exe') -or -not (Test-Path -LiteralPath $e)) { $problems += "$($r.Sys.name): the program isn't there ($e)." ; continue }
            if ($r.Launch.Text -notlike '*{rom}*') { $problems += "$($r.Sys.name): the options need {rom} where the game goes." ; continue }
            $emus[$r.Sys.id] = [ordered]@{ exe = $e; launch = $r.Launch.Text.Trim(); tag = $r.Sys.name }
        }
        if ($problems.Count) { Say ("Please check:`n`n" + ($problems -join "`n")) 'Warning'; if ($Auto) { exit 2 }; continue }
        break
    }

    # ---------------------------------------------------------------- Python (once), the helper, the settings
    $wait = New-Object Windows.Forms.Form
    $wait.Text = 'Retro Cloud Steam'; $wait.Size = New-Object Drawing.Size(420, 120); $wait.StartPosition = 'CenterScreen'
    $wl = New-Object Windows.Forms.Label; $wl.Text = 'Setting up... (the first time it downloads about 11 MB)'; $wl.Location = New-Object Drawing.Point(16, 22); $wl.Size = New-Object Drawing.Size(380, 40)
    $wait.Controls.Add($wl); if (-not $Auto) { $wait.Show(); $wait.Refresh() }
    New-Item -ItemType Directory -Force -Path $RcHome, $App | Out-Null
    if (-not (Test-Path -LiteralPath (Join-Path $PyDir 'pythonw.exe'))) {
        $zip = Join-Path $RcHome 'python.zip'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        if ($env:RC_STEAM_PYZIP) { Copy-Item -LiteralPath $env:RC_STEAM_PYZIP -Destination $zip } else { (New-Object Net.WebClient).DownloadFile($PyUrl, $zip) }
        if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower() -ne $PySha) {
            Remove-Item -LiteralPath $zip -Force
            throw "Python's download didn't match the expected fingerprint, so it wasn't used. Try again later."
        }
        Expand-Archive -LiteralPath $zip -DestinationPath $PyDir -Force
        Remove-Item -LiteralPath $zip -Force
    }
    Stop-Helper
    foreach ($p in $Files.PSObject.Properties) {
        $t = Join-Path $RcHome $p.Name
        New-Item -ItemType Directory -Force -Path (Split-Path $t) | Out-Null
        [IO.File]::WriteAllBytes($t, [Convert]::FromBase64String($p.Value))
    }
    $cfg = [ordered]@{ device = $Device; steam = $steam; user = $acct.SelectedItem.Id; roms = $roms; emulators = $emus }
    [IO.File]::WriteAllText($ConfigPath, ($cfg | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false)))

    $pyw = Join-Path $PyDir 'pythonw.exe'
    $script = Join-Path $App 'steam_helper.py'
    if ($env:RC_STEAM_NOSTART -ne '1') {
        $sh = (New-Object -ComObject WScript.Shell).CreateShortcut($Startup)
        $sh.TargetPath = $pyw; $sh.Arguments = '"' + $script + '"'; $sh.WorkingDirectory = $App; $sh.Description = 'Retro Cloud: Add to Steam'
        $sh.Save()
        Start-Process -FilePath $pyw -ArgumentList ('"' + $script + '"') -WorkingDirectory $App
    }
    $wait.Close()
    $n = @($emus.Values | Where-Object { $_ }).Count
    Say ("All set. In a minute or so, Add to Steam shows on Retro Cloud for $DeviceName ($n console" + $(if ($n -eq 1) { '' } else { 's' }) + " set up).`n`nRun this file again any time to add or change an emulator.")
}
catch {
    Say ("Something went wrong: " + $_.Exception.Message) 'Error'
    exit 1
}
