@echo off
cd /d "%~dp0"
echo Starting the two Phase 3 test productions on this PC (nothing is uploaded or published)...
docker compose exec app python -m creatoros.production.demo run
if errorlevel 1 (echo It did not start. Is CreatorOS running? Run START.cmd first. & pause & exit /b 1)
start "" http://localhost:8000/productions
echo The worker renders them now (a few minutes). Refresh the productions page to see them finish.
pause
