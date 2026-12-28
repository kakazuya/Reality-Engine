@echo off
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0wake_tick.ps1"
exit /b %ERRORLEVEL%
