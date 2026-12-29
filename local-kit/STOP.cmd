@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0claude-chat\start.ps1" -Stop
docker compose stop
echo Stopped. Your data is kept; START.cmd brings it back.
pause
