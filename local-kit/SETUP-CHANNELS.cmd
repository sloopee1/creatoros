@echo off
rem Saves each channel's CreatorOS settings (pipeline, voice, format and copyright rules), weekly targets and
rem ranked idea lists. It never creates or connects a YouTube channel, and uploads nothing. Safe to run twice.
cd /d "%~dp0"
docker compose exec -T app python -m creatoros.channel_setup /app/phase10/channels/setup.json
echo.
echo Done. Open http://localhost:8000 to see the ideas.
pause
