@echo off
rem Lets one MacBook open CreatorOS on this PC over Tailscale, even while Windows is locked.
rem It turns on Windows' own remote login (OpenSSH) for one key only: no passwords, no commands, no files, and it can
rem reach nothing except CreatorOS (ports 8000 and 1411). Only devices on your Tailscale account can knock.
net session >nul 2>&1
if errorlevel 1 (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0link.ps1"
pause
