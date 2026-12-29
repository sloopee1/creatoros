@echo off
rem Updates CreatorOS on this PC to the new code in creatoros-src.tar.gz.
rem 1. saves a copy of the database first, 2. rebuilds and restarts, 3. adds channel settings and tries the footage
rem sources once, 4. puts the clip fetcher in charge of itself. It also restarts the hidden chat helper. Then it opens the page.
rem Your data, sign-in and channel connection are kept. Nothing is uploaded to YouTube.
cd /d "%~dp0"
if not exist .env (echo Run SETUP.cmd first. & pause & exit /b 1)
if not exist "%~dp0clip-requests" mkdir "%~dp0clip-requests"
if not exist "%~dp0..\episodes" mkdir "%~dp0..\episodes"
if not exist "%~dp0..\episodes\_jobs" mkdir "%~dp0..\episodes\_jobs"
if not exist "%~dp0..\episodes\_control\answers" mkdir "%~dp0..\episodes\_control\answers"
if not exist "%~dp0..\research\winning" mkdir "%~dp0..\research\winning"
if not exist "%~dp0..\check-out" mkdir "%~dp0..\check-out"
if not exist "%~dp0..\0 START HERE\2 Uploaded" mkdir "%~dp0..\0 START HERE\2 Uploaded"
rem The chat helper: makes the folders the chat needs and starts again with the new code. Hidden, one copy only.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0claude-chat\start.ps1" -Restart
set "CLIPS_FOUND=%USERPROFILE%\Ecom\Claude\HQ\tvclips"
findstr /b "CLIPS_DIR=" .env >nul 2>&1
if errorlevel 1 if exist "%CLIPS_FOUND%" (echo.>> .env& echo CLIPS_DIR=%CLIPS_FOUND:\=/%>> .env)
echo Step 1 of 4: saving a copy of the database...
docker compose up -d db
if errorlevel 1 (echo Docker could not start. Is Docker Desktop open? & pause & exit /b 1)
timeout /t 8 >nul
docker compose exec -T db pg_dump -U postgres creatoros > backup-before-update.sql
if errorlevel 1 (echo The backup failed, so nothing was changed. Tell Claude. & pause & exit /b 1)
for %%A in (backup-before-update.sql) do if %%~zA LSS 1000 (echo The backup looks empty, so nothing was changed. Tell Claude. & pause & exit /b 1)
echo Saved backup-before-update.sql
echo Step 2 of 4: rebuilding CreatorOS with the new code (a few minutes)...
docker compose up -d --build
if errorlevel 1 (echo The rebuild failed. Your data is untouched. Tell Claude. & pause & exit /b 1)
echo Step 3 of 4: waiting for it to start...
set /a tries=0
:wait
timeout /t 5 >nul
set /a tries+=1
docker compose exec -T app python -c "import urllib.request as u;u.urlopen('http://localhost:8000/healthz')" >nul 2>&1
if errorlevel 1 if %tries% LSS 36 goto wait
docker compose exec -T app python -m creatoros.channel_setup /app/phase10/channels/setup.json
echo Trying each footage source once...
docker compose exec -T app python -m creatoros.acquisition selftest > sourcing-selftest.txt 2>&1
if errorlevel 1 (echo The footage sources did not answer. CreatorOS still works. Claude can read sourcing-selftest.txt.) else (echo The footage sources work.)
echo Step 4 of 4: setting up the clip fetcher...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0clip-fetcher\install.ps1"
start "" http://localhost:8000/
echo Done. CreatorOS is open in your browser. You can close this window.
if not "%1"=="nopause" pause
exit /b 0
