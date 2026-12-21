@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File elevenlabs-key.ps1
pause
