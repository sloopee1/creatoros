@echo off
rem Restarts the separate clip fetcher so it runs the newest version. It keeps its pause and its queue.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0clip-fetcher\install.ps1"
echo Done. You can close this window.
pause
