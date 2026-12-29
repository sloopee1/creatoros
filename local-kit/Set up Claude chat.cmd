@echo off
rem Once only: puts Claude Code on this PC if it is missing and opens Anthropic's own sign-in. It says what it does and waits for a key first.
title Set up Claude chat
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\creatoros-local\claude-chat\setup.ps1"
pause
