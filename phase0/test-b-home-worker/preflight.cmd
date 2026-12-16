@echo off
rem CreatorOS Phase 0, test B preflight. Test code, not product code.
rem Checks, before the overnight benchmark, that a container on this PC can
rem use the graphics card to encode and decode video, and how fast.
rem Reads one existing source file read-only. Writes only to .\results.
setlocal
cd /d "%~dp0"
if not exist results mkdir results
set OUT=results\preflight.txt
set IMG=lscr.io/linuxserver/ffmpeg:latest
set SRC=C:\Users\hamda\Ecom\Claude\HQ\tvclips\dexter-ep02\src
set FILE=v6Z-a47DkD4.mp4

echo CreatorOS Phase 0 preflight > %OUT%
echo Started %DATE% %TIME% >> %OUT%

echo Step 1 of 7: recording hardware...
echo ==== RAM installed (GB) >> %OUT%
powershell -NoProfile -Command "[math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB,1)" >> %OUT% 2>&1
echo ==== Windows >> %OUT%
ver >> %OUT%
echo ==== GPU before >> %OUT%
nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version,temperature.gpu,power.draw --format=csv >> %OUT% 2>&1
echo ==== Docker >> %OUT%
docker version --format "client {{.Client.Version}} server {{.Server.Version}}" >> %OUT% 2>&1
docker info --format "cpus {{.NCPU}} mem_bytes {{.MemTotal}} os {{.OperatingSystem}}" >> %OUT% 2>&1

echo Step 2 of 7: downloading the video tool image (first run only, can take a few minutes)...
docker pull %IMG% >> %OUT% 2>&1

echo Step 3 of 7: card encode test...
echo ==== T1 card encode (h264_nvenc), synthetic 1080p, 60 s of video >> %OUT%
docker run --rm --gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all %IMG% -hide_banner -benchmark -f lavfi -i testsrc2=size=1920x1080:rate=30 -t 60 -c:v h264_nvenc -preset p5 -b:v 8M -f null - >> %OUT% 2>&1
echo T1 exit code %ERRORLEVEL% >> %OUT%

echo Step 4 of 7: processor encode test...
echo ==== T2 processor encode (libx264 veryfast), same input >> %OUT%
docker run --rm %IMG% -hide_banner -benchmark -f lavfi -i testsrc2=size=1920x1080:rate=30 -t 60 -c:v libx264 -preset veryfast -crf 20 -f null - >> %OUT% 2>&1
echo T2 exit code %ERRORLEVEL% >> %OUT%

echo Step 5 of 7: real footage, card decode and card encode...
echo ==== T3 real footage, card decode + card encode, 120 s >> %OUT%
docker run --rm --gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all -v "%SRC%:/src:ro" %IMG% -hide_banner -benchmark -hwaccel cuda -ss 60 -t 120 -i /src/%FILE% -an -c:v h264_nvenc -preset p5 -b:v 8M -f null - >> %OUT% 2>&1
echo T3 exit code %ERRORLEVEL% >> %OUT%

echo Step 6 of 7: real footage, processor decode and card encode...
echo ==== T4 real footage, processor decode + card encode, 120 s >> %OUT%
docker run --rm --gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all -v "%SRC%:/src:ro" %IMG% -hide_banner -benchmark -ss 60 -t 120 -i /src/%FILE% -an -c:v h264_nvenc -preset p5 -b:v 8M -f null - >> %OUT% 2>&1
echo T4 exit code %ERRORLEVEL% >> %OUT%

echo Step 7 of 7: real footage, processor only...
echo ==== T5 real footage, processor decode + processor encode, 120 s >> %OUT%
docker run --rm -v "%SRC%:/src:ro" %IMG% -hide_banner -benchmark -ss 60 -t 120 -i /src/%FILE% -an -c:v libx264 -preset veryfast -crf 20 -f null - >> %OUT% 2>&1
echo T5 exit code %ERRORLEVEL% >> %OUT%

echo ==== GPU after >> %OUT%
nvidia-smi --query-gpu=memory.used,temperature.gpu,power.draw --format=csv >> %OUT% 2>&1
echo Finished %DATE% %TIME% >> %OUT%

echo.
echo Finished. Results are saved in the results folder.
echo Tell Claude "preflight done". You can close this window.
pause
