@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: creating .venv and installing packages...
  py -3.14 -m venv .venv 2>nul || python -m venv .venv || goto :fail
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail
)
rem Packages added after the first install (olefile reads Outlook .msg emails).
".venv\Scripts\python.exe" -c "import olefile" 2>nul || ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt

if /i "%~1"=="--console" (
  ".venv\Scripts\python.exe" run_tracker.pyw --console
  goto :eof
)
if /i "%~1"=="--test" (
  ".venv\Scripts\python.exe" -m unittest discover -s tests -v
  goto :eof
)
start "" ".venv\Scripts\pythonw.exe" run_tracker.pyw
goto :eof

:fail
echo.
echo Setup failed. Check that Python 3.14 is installed (py -3.14 --version).
pause
exit /b 1
