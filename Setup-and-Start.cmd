@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-mixcut.ps1" %*
if errorlevel 1 (
    echo Setup stopped. See the error message above.
    pause
    exit /b 1
)
