@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
where py >nul 2>nul
if not errorlevel 1 goto run_py
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.10+ is required. https://www.python.org/downloads/
    exit /b 1
)
python server.py %*
exit /b %errorlevel%
:run_py
py -3 server.py %*
exit /b %errorlevel%
