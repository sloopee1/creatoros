@echo off
cd /d "%~dp0"
if not exist .env (echo Run SETUP.cmd first. & pause & exit /b 1)
rem The chat helper: hidden, one copy only. It also makes the folders the chat needs, so it comes before Docker.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0claude-chat\start.ps1"
echo Starting CreatorOS (the first start builds it and takes a few minutes)...
docker compose up -d --build
if errorlevel 1 (echo Docker could not start it. Is Docker Desktop open? & pause & exit /b 1)
timeout /t 8 >nul
start "" http://localhost:1411
start "" http://localhost:8000
echo Running. Close this window any time; CreatorOS keeps running until STOP.cmd or Docker Desktop is closed.
pause
