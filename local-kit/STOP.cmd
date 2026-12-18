@echo off
cd /d "%~dp0"
docker compose stop
echo Stopped. Your data is kept; START.cmd brings it back.
pause
