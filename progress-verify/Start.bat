@echo off
rem Site checks: double-click to start. The first time, and after an update, it sets itself up (needs the internet).
setlocal
set "AGAIN="
set /a TRIES=0
cd /d "%~dp0"
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -c "import pip" >nul 2>&1
if errorlevel 1 goto create
fc /b requirements.txt ".venv\installed.txt" >nul 2>&1
if errorlevel 1 goto install
goto run

:create
set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto nopython
%PY% -m venv --clear .venv
if errorlevel 1 goto failed

:install
echo Setting up. This takes a few minutes.
"%VPY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
"%VPY%" -m progress_verify setup
if errorlevel 1 echo The camera rules are not ready yet. The screen still opens, and it tries again when a camera starts.
copy /y requirements.txt ".venv\installed.txt" >nul

:run
"%VPY%" -m progress_verify serve %* %AGAIN%
set "CODE=%errorlevel%"
if "%CODE%"=="0" exit /b
rem 2 means it could not start at all (the port is taken): starting again would not help.
if not "%CODE%"=="2" goto restart
pause
exit /b 2

:restart
rem It crashed or was ended: the cameras must not stay unwatched.
set /a TRIES+=1
set "WAIT=11"
if %TRIES% gtr 5 set "WAIT=61"
echo Site checks stopped unexpectedly (code %CODE%). Starting it again shortly; close this window to stop.
ping -n %WAIT% 127.0.0.1 >nul
set "AGAIN=--no-browser"
goto run

:nopython
echo Python 3.10 or newer is needed. Get it from https://www.python.org/downloads/
echo During its setup tick "Add python.exe to PATH", then double-click this file again.
pause
exit /b 1

:failed
echo Setup did not finish. Check the internet connection, close any Site checks window and double-click this file again.
pause
exit /b 1
