@echo off
:: Lets your Retro Cloud hub copy games to this PC's game folders over SSH (run once; asks for administrator rights)
setlocal
net session >nul 2>&1
if errorlevel 1 (
    rem Not elevated yet: start this same file again as administrator, and leave this window.
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
set "RC_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:RC_SELF); $i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)"
pause
exit /b
##PS##
# Retro Cloud: let the hub copy games to this PC.
#
# The hub sends games into this PC's own game folders (and adds Steam shortcuts) over SSH, signing in with its own key.
# This script, run once as administrator:
#   1. installs Windows' own OpenSSH Server if it isn't there yet, and starts it with Windows,
#   2. adds the hub's public key to OpenSSH's administrators_authorized_keys (the file OpenSSH uses for accounts in the
#      Administrators group), written without a byte order mark and with the permissions sshd insists on.
# Nothing else changes. The key is filled in by the dashboard when this script is downloaded from its Toolbox.
$ErrorActionPreference = 'Stop'
$Key = if ($env:RC_HUB_SSH_KEY) { $env:RC_HUB_SSH_KEY } else { '__RC_HUB_SSH_KEY__' }
if ($Key -notmatch '^ssh-(ed25519|rsa) ') {
    Write-Host "  This copy has no hub key in it. Download it again from your Retro Cloud dashboard's Toolbox." -ForegroundColor Yellow
    return
}

Write-Host ''
Write-Host '  Retro Cloud: letting the hub copy games to this PC' -ForegroundColor Cyan
Write-Host ''

# 1. OpenSSH Server (part of Windows 10 1809 and later; installed on demand)
$cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
if ($cap -and $cap.State -ne 'Installed') {
    Write-Host '  Installing OpenSSH Server (a Windows feature, takes a minute)...'
    Add-WindowsCapability -Online -Name $cap.Name | Out-Null
}
Set-Service sshd -StartupType Automatic
if ((Get-Service sshd).Status -ne 'Running') { Start-Service sshd }
# Windows makes this rule when OpenSSH Server is installed; make sure it's there and on.
if (-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Private | Out-Null
}

# 2. The hub's key, for accounts in the Administrators group
$file = Join-Path $env:ProgramData 'ssh\administrators_authorized_keys'
$existing = if (Test-Path $file) { [IO.File]::ReadAllText($file) } else { '' }
if ($existing -notmatch [regex]::Escape(($Key -split ' ')[1])) {
    $text = $existing.TrimEnd("`r", "`n")
    $text = if ($text) { "$text`r`n$Key`r`n" } else { "$Key`r`n" }
    [IO.File]::WriteAllText($file, $text, (New-Object Text.UTF8Encoding $false))
    Write-Host "  Added the hub's key." -ForegroundColor Green
} else {
    Write-Host "  The hub's key was already there."
}
icacls $file /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F' | Out-Null
Restart-Service sshd
Write-Host ''
Write-Host "  Done. This PC's card on the dashboard's ROMs tab turns on within a minute." -ForegroundColor Green
Write-Host "  (Signed in here as $env:USERNAME: that's the user name to give the hub, on this PC's address.)"
Write-Host ''
