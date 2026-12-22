@echo off
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py -3
if not exist ".venv\Scripts\python.exe" (
  echo [setup] Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 goto fail
)
echo [setup] Installing packages...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m app.cli ensure-password
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m app
pause
exit /b 0
:fail
echo.
echo [error] Setup failed. Python 3.10+ is required.
pause
exit /b 1
