@echo off
setlocal
pushd "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Status-NitcWifi.ps1" %*
set "rc=%errorlevel%"
popd
echo.
pause
exit /b %rc%
