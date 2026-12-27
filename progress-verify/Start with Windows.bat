@echo off
rem Makes Site checks start by itself when you sign in to Windows. Double-click again to turn that off.
setlocal
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Site checks.cmd"
if exist "%LINK%" goto off
> "%LINK%" echo @start "Site checks" /min cmd /c ""%~dp0Start.bat" --no-browser"
if not exist "%LINK%" goto failed
echo Site checks will now start by itself when you sign in to Windows.
pause
exit /b
:off
del "%LINK%"
echo Site checks will no longer start by itself.
pause
exit /b
:failed
echo That did not work.
pause
exit /b 1
