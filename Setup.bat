@echo off
:: Retro Cloud setup: installs the dashboard and save bridges on this PC (the hub). Double-click it.
::
:: 1. Makes sure Python 3 is installed (offers to install it with winget, Windows' own installer, if it isn't).
:: 2. Asks Windows for administrator rights (needed once, for the firewall rule on your home network).
:: 3. Opens the setup wizard (install\wizard.py) in your browser, which asks the rest.
setlocal
cd /d "%~dp0"

net session >nul 2>&1
if errorlevel 1 (
    echo Asking Windows for administrator rights...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

rem The first real Python on the PATH (the Microsoft Store's "python.exe" stub, in WindowsApps, only opens the Store)
set "PY="
for %%P in (python.exe py.exe) do (
    for /f "delims=" %%X in ('where %%P 2^>nul ^| findstr /v /i "WindowsApps"') do if not defined PY set "PY=%%X"
)

if not defined PY (
    echo.
    echo Retro Cloud needs Python 3 ^(free, from python.org^).
    choice /m "Install it now with winget"
    if errorlevel 2 (
        echo Install Python 3.12 or newer from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^), then run Setup again.
        pause
        exit /b 1
    )
    winget install --id Python.Python.3.12 -e --scope machine --accept-package-agreements --accept-source-agreements
    set "PY=%ProgramFiles%\Python312\python.exe"
    if not exist "%ProgramFiles%\Python312\python.exe" (
        echo Python was installed: close this window and run Setup again so Windows finds it.
        pause
        exit /b 1
    )
)

echo Starting the Retro Cloud setup wizard...
"%PY%" "%~dp0install\wizard.py"
pause
