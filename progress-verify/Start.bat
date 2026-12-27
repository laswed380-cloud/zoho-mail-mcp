@echo off
rem Site checks: double-click to start. The first time, it sets itself up (needs the internet).
setlocal
cd /d "%~dp0"
if exist ".venv\.ready" goto run

set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto nopython

echo Setting up. This happens once and takes a few minutes.
%PY% -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python -m pip install --disable-pip-version-check -r requirements.txt opencv-python-headless
if errorlevel 1 goto failed
echo ok> ".venv\.ready"

:run
.venv\Scripts\python -m progress_verify serve %*
pause
exit /b

:nopython
echo Python 3.10 or newer is needed. Get it from https://www.python.org/downloads/
echo During its setup tick "Add python.exe to PATH", then double-click this file again.
pause
exit /b 1

:failed
echo Setup did not finish. Check the internet connection and double-click this file again.
pause
exit /b 1
