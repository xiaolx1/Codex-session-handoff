@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Windows.ps1"
set "installExit=%errorlevel%"
pause
exit /b %installExit%
