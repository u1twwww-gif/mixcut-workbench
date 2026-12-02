@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-mixcut.ps1" -CoreOnly -NoLaunch -Auditions
if errorlevel 1 (
    pause
    exit /b 1
)
if exist "voice-audition\index.html" start "" "%~dp0voice-audition\index.html"
