@echo off
rem Starts the clip recorder in Docker. It keeps running in the background (and after restarts of Docker),
rem watching queue.txt in this folder; Claude adds lines there. Recordings go to the clips folder here.
rem It never signs in to YouTube. If YouTube shows a bot check it stops for 24 hours and does not get around it.
cd /d "%~dp0"
if not exist queue.txt echo # url ^| folder>queue.txt
docker build -q -t clip-recorder . || (echo Build failed. & pause & exit /b 1)
docker rm -f clip-recorder >nul 2>&1
docker run -d --name clip-recorder --restart unless-stopped --shm-size=1g -v "%~dp0:/work" clip-recorder || (echo Start failed. & pause & exit /b 1)
echo.
echo Clip recorder is running. Progress: recorder-log.txt in the clips folder. You can close this window.
timeout /t 8 >nul
