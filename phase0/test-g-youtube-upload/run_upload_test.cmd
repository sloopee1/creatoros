@echo off
rem CreatorOS Phase 0, test G: one PRIVATE test upload through the YouTube API. Test code.
rem Do not run until Claude has confirmed the Google Cloud project and you have said go.
rem What it does: makes a 10-second colour-bar clip, asks you to sign in to Google in your browser,
rem shows the channel name and waits for you to type YES, uploads the clip as PRIVATE, checks its
rem status for two minutes, cancels the access it was given, and writes results\g_upload_evidence.json.
rem It downloads one small image (python:3.12-slim) and two Google libraries inside a throwaway container.
rem Your client file stays in %USERPROFILE%\CreatorOS-secrets, outside the folder Claude can read.
setlocal
cd /d "%~dp0"
set SEC=%USERPROFILE%\CreatorOS-secrets
if not exist "%SEC%\client_secret*.json" goto nosecret
if not exist results mkdir results
docker info >nul 2>&1
if errorlevel 1 goto nodocker
echo Step 1 of 2: making the test clip...
docker run --rm -v "%CD%\results:/results" lscr.io/linuxserver/ffmpeg:latest -hide_banner -loglevel error -y -f lavfi -i smptebars=size=1280x720:rate=30 -f lavfi -i sine=frequency=440:sample_rate=48000 -t 10 -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest /results/g_test_clip.mp4
if errorlevel 1 goto failed
echo Step 2 of 2: sign-in and private upload...
docker run --rm -it -p 127.0.0.1:8765:8765 -e EXPECTED_CHANNEL_TITLE="Character Trial" -v "%SEC%:/secrets:ro" -v "%CD%\results:/results" -v "%CD%\kit-g:/kit:ro" python:3.12-slim sh -c "pip install -q --root-user-action=ignore google-api-python-client google-auth-oauthlib && python /kit/upload_test.py"
echo.
echo Finished. Tell Claude "upload test done" and what the Visibility column in YouTube Studio says.
goto end
:nosecret
echo No client_secret file found in %SEC%. Follow the steps Claude gave you first. Nothing was uploaded.
goto end
:nodocker
echo Docker Desktop is not running. Open it and try again. Nothing was uploaded.
goto end
:failed
echo The test clip could not be made. Nothing was uploaded.
:end
echo.
pause
