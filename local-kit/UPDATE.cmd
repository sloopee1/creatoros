@echo off
rem Updates CreatorOS on this PC to the new code in creatoros-src.tar.gz.
rem 1. saves a copy of the database first, 2. rebuilds and restarts, 3. opens the page.
rem Your data, sign-in and channel connection are kept. Nothing is uploaded to YouTube.
cd /d "%~dp0"
if not exist .env (echo Run SETUP.cmd first. & pause & exit /b 1)
echo Step 1 of 3: saving a copy of the database...
docker compose up -d db
if errorlevel 1 (echo Docker could not start. Is Docker Desktop open? & pause & exit /b 1)
timeout /t 8 >nul
docker compose exec -T db pg_dump -U postgres creatoros > backup-before-update.sql
if errorlevel 1 (echo The backup failed, so nothing was changed. Tell Claude. & pause & exit /b 1)
for %%A in (backup-before-update.sql) do if %%~zA LSS 1000 (echo The backup looks empty, so nothing was changed. Tell Claude. & pause & exit /b 1)
echo Saved backup-before-update.sql
echo Step 2 of 3: rebuilding CreatorOS with the new code (a few minutes)...
docker compose up -d --build
if errorlevel 1 (echo The rebuild failed. Your data is untouched. Tell Claude. & pause & exit /b 1)
echo Step 3 of 3: waiting for it to start...
timeout /t 15 >nul
start "" http://localhost:8000
echo Done. CreatorOS is open in your browser. You can close this window.
pause
