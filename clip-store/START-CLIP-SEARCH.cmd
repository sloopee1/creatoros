@echo off
rem Starts the helper that adds every new clip to "Search my clips.html" by itself. Free, and it runs on this PC only.
rem The first run downloads about 1 GB: Python, ffmpeg and a speech model. Later runs start straight away.
cd /d "%~dp0"
set "CLIPS=%USERPROFILE%\Ecom\Claude\HQ\tvclips"
if not exist "%CLIPS%" (echo The clip folder was not found. Tell Claude. & pause & exit /b 1)
echo CLIPS=%CLIPS:\=/%> .env
docker compose up -d --build
if errorlevel 1 (echo It could not start. Is Docker Desktop open? & pause & exit /b 1)
echo Done. New clips are now added to your search by themselves. You can close this window.
pause
