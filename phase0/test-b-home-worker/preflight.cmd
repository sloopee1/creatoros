@echo off
rem CreatorOS Phase 0, test B preflight, version 2. Test code, not product code.
rem Checks, before the overnight benchmark, that a container on this PC can
rem use the graphics card to encode and decode video, and how fast.
rem Version 2 also records why a card container fails to start, if it does.
rem Reads one existing source file read-only. Writes only to .\results.
rem Downloads nothing new: it uses the video tool image already on this PC.
setlocal
cd /d "%~dp0"
if not exist results mkdir results
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set TS=%%i
set OUT=results\preflight_%TS%.txt
set IMG=lscr.io/linuxserver/ffmpeg:latest
set SRC=C:\Users\hamda\Ecom\Claude\HQ\tvclips\dexter-ep02\src
set FILE=v6Z-a47DkD4.mp4
set WSL_UTF8=1
set ENC=-c:v h264_nvenc -preset p5 -b:v 8M -f null -
set SYN=-hide_banner -benchmark -f lavfi -i testsrc2=size=1920x1080:rate=30 -t 60

echo CreatorOS Phase 0 preflight v2 > %OUT%
echo Started %DATE% %TIME% >> %OUT%

echo Step 1 of 8: recording hardware...
echo ==== RAM installed (GB) >> %OUT%
powershell -NoProfile -Command "[math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB,1)" >> %OUT% 2>&1
echo ==== Windows >> %OUT%
ver >> %OUT%
echo ==== Last full restart of Windows >> %OUT%
powershell -NoProfile -Command "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')" >> %OUT% 2>&1
echo ==== GPU before >> %OUT%
nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version,temperature.gpu,power.draw --format=csv >> %OUT% 2>&1
echo ==== WSL >> %OUT%
wsl --version >> %OUT% 2>&1
echo ==== Docker >> %OUT%
docker version --format "client {{.Client.Version}} server {{.Server.Version}}" >> %OUT% 2>&1
docker info --format "cpus {{.NCPU}} mem_bytes {{.MemTotal}} os {{.OperatingSystem}} kernel {{.KernelVersion}}" >> %OUT% 2>&1
docker image inspect %IMG% --format "image {{.Id}} created {{.Created}}" >> %OUT% 2>&1

echo Step 2 of 8: checking which driver files Docker can see...
echo ==== D1 driver folders visible to Docker >> %OUT%
docker run --rm --entrypoint sh -v /usr/lib/wsl:/w:ro %IMG% -c "ls -la /w/drivers 2>&1 | grep -i -E 'nv|total'; for d in /w/drivers/nv_dispi*; do echo FOLDER $d; ls $d | wc -l; ls $d | grep -i -E 'fbc|encode|cuvid|nvidia-smi|nvidia-ml|libcuda'; done; echo LIB; ls /w/lib" >> %OUT% 2>&1
echo D1 exit code %ERRORLEVEL% >> %OUT%

echo Step 3 of 8: can a container see the card at all...
echo ==== G1 card visible in a container (default settings) >> %OUT%
docker run --rm --gpus=all --entrypoint nvidia-smi %IMG% >> %OUT% 2>&1
echo G1 exit code %ERRORLEVEL% >> %OUT%

echo Step 4 of 8: card encode test, three ways of starting the container...
set GPUOPT=
echo ==== T1a card encode, synthetic 1080p 60 s, capabilities=all >> %OUT%
docker run --rm --gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all %IMG% %SYN% %ENC% >> %OUT% 2>&1
set RC=%ERRORLEVEL%
echo T1a exit code %RC% >> %OUT%
if "%RC%"=="0" if not defined GPUOPT set GPUOPT=--gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all

echo ==== T1b card encode, synthetic 1080p 60 s, image default capabilities >> %OUT%
docker run --rm --gpus=all %IMG% %SYN% %ENC% >> %OUT% 2>&1
set RC=%ERRORLEVEL%
echo T1b exit code %RC% >> %OUT%
if "%RC%"=="0" if not defined GPUOPT set GPUOPT=--gpus=all

echo ==== T1c card encode, synthetic 1080p 60 s, capabilities=compute,video,utility >> %OUT%
docker run --rm --gpus=all -e "NVIDIA_DRIVER_CAPABILITIES=compute,video,utility" %IMG% %SYN% %ENC% >> %OUT% 2>&1
set RC=%ERRORLEVEL%
echo T1c exit code %RC% >> %OUT%
if "%RC%"=="0" if not defined GPUOPT set GPUOPT=--gpus=all -e "NVIDIA_DRIVER_CAPABILITIES=compute,video,utility"

echo ==== Card container option chosen for T3 and T4 >> %OUT%
if defined GPUOPT (echo %GPUOPT% >> %OUT%) else (echo NONE WORKED >> %OUT%)

echo Step 5 of 8: processor encode test...
echo ==== T2 processor encode (libx264 veryfast), same input >> %OUT%
docker run --rm %IMG% %SYN% -c:v libx264 -preset veryfast -crf 20 -f null - >> %OUT% 2>&1
echo T2 exit code %ERRORLEVEL% >> %OUT%

echo Step 6 of 8: real footage, card decode and card encode...
echo ==== T3 real footage, card decode + card encode, 120 s >> %OUT%
if not defined GPUOPT goto skip3
docker run --rm %GPUOPT% -v "%SRC%:/src:ro" %IMG% -hide_banner -benchmark -hwaccel cuda -ss 60 -t 120 -i /src/%FILE% -an %ENC% >> %OUT% 2>&1
echo T3 exit code %ERRORLEVEL% >> %OUT%
goto step7
:skip3
echo T3 SKIPPED: no card container started >> %OUT%

:step7
echo Step 7 of 8: real footage, processor decode and card encode...
echo ==== T4 real footage, processor decode + card encode, 120 s >> %OUT%
if not defined GPUOPT goto skip4
docker run --rm %GPUOPT% -v "%SRC%:/src:ro" %IMG% -hide_banner -benchmark -ss 60 -t 120 -i /src/%FILE% -an %ENC% >> %OUT% 2>&1
echo T4 exit code %ERRORLEVEL% >> %OUT%
goto step8
:skip4
echo T4 SKIPPED: no card container started >> %OUT%

:step8
echo Step 8 of 8: real footage, processor only...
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
