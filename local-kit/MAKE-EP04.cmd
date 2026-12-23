@echo off
rem Updates CreatorOS, then makes the first full draft of Character Trial EP04 (Doakes) in it, ready for your review.
rem The clips and the voice are already prepared in the ep04 folder next to this one. Nothing is uploaded or published.
cd /d "%~dp0"
if not exist ..\ep04\clips\script.txt (echo The ep04 folder is missing. Tell Claude. & pause & exit /b 1)
call UPDATE.cmd nopause
if errorlevel 1 exit /b 1
echo.
echo Copying the EP04 clips and voice into CreatorOS...
docker compose exec -T app sh -c "mkdir -p /data/voice-saved && rm -rf /data/ep04"
docker compose cp ..\ep04\voice\. app:/data/voice-saved
if errorlevel 1 (echo The voice did not copy. Tell Claude. & pause & exit /b 1)
docker compose cp ..\ep04\clips app:/data/ep04
if errorlevel 1 (echo The clips did not copy. Tell Claude. & pause & exit /b 1)
docker compose exec -T app python -m creatoros.production.episode import /data/ep04 "Official Paramount+ upload; short excerpts; commentary use"
if errorlevel 1 (echo The clips were not registered. Tell Claude. & pause & exit /b 1)
docker compose exec -T app python -m creatoros.production.episode start /data/ep04/script.txt "Doakes Was Right About Dexter All Along" "Character Trial" elevenlabs_prepaid 1080 > ep04-started.txt 2>&1
if errorlevel 1 (type ep04-started.txt & echo It did not start. Claude can read ep04-started.txt. & pause & exit /b 1)
type ep04-started.txt
start "" http://localhost:8000/productions
echo.
echo CreatorOS is making EP04 now. Leave the PC on; it can take up to an hour. The Productions page shows progress.
pause
