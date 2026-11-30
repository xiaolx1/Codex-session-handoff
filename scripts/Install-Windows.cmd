@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dpn0.ps1"
set "installExit=%errorlevel%"
pause
exit /b %installExit%
