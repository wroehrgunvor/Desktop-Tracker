@echo off
setlocal
cd /d "%~dp0"

set "PY_EXE="
where python >nul 2>nul && set "PY_EXE=python"
if not defined PY_EXE (
    if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" (
        set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    )
)

if not defined PY_EXE (
    echo Could not find Python installation. Please ensure Python 3 is installed.
    pause
    exit /b 1
)

echo Starting BOSTCO Map Operations ^& Piping Planner on http://127.0.0.1:8765 ...
"%PY_EXE%" server.py --port 8765
pause
