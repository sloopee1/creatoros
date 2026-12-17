@echo off
rem CreatorOS Phase 0, tests B and F: home PC benchmark starter. Test code, not product code.
rem Double-click before bed. It waits until 2:00 am, then runs the benchmark.
rem "overnight.cmd dry" (or dryrun.cmd) runs a two-minute rehearsal straight away.
rem Reads the Character Trial EP02 source files and narration read-only.
rem Writes only small result files to .\results. Downloads nothing: it uses the
rem video tool image already on this PC. Work files live inside the container
rem and are removed when it exits.
setlocal
cd /d "%~dp0"
set MODE=%1
if "%MODE%"=="" set MODE=full
set IMG=lscr.io/linuxserver/ffmpeg:latest
set HQ=C:\Users\hamda\Ecom\Claude\HQ\tvclips\dexter-ep02
set NAME=creatoros_p0_bench

if not exist kit\run.sh goto nokit
if not exist "%HQ%\src" goto nosrc
docker info >nul 2>&1
if errorlevel 1 goto nodocker
docker image inspect %IMG% >nul 2>&1
if errorlevel 1 goto noimage
docker inspect %NAME% >nul 2>&1
if not errorlevel 1 goto already

if "%MODE%"=="dry" goto run
echo.
echo The benchmark starts at 2:00 am and takes roughly two hours.
echo Leave this window open, leave Docker Desktop running and leave the PC on.
echo To cancel before 2:00 am, close this window.
echo.
powershell -NoProfile -Command "$n=Get-Date; $t=$n.Date.AddHours(2); if ($n -ge $t) { $t=$t.AddDays(1) }; Start-Sleep -Seconds ([int]($t-$n).TotalSeconds)"
for /f %%h in ('powershell -NoProfile -Command "(Get-Date).Hour"') do set HR=%%h
if "%HR%"=="" goto run
if %HR% GEQ 8 goto missed

:run
set TRIES=0
:waitdocker
docker info >nul 2>&1
if not errorlevel 1 goto dockerok
set /a TRIES+=1
if %TRIES% GEQ 12 goto nodocker
timeout /t 10 /nobreak >nul
goto waitdocker

:dockerok
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set TS=%%i
set RUN=results\overnight_%MODE%_%TS%
mkdir "%RUN%"
echo Started %DATE% %TIME% mode %MODE% > "%RUN%\host.txt"
ver >> "%RUN%\host.txt"
powershell -NoProfile -Command "'Last restart ' + (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')" >> "%RUN%\host.txt" 2>&1
nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version,temperature.gpu,power.draw --format=csv >> "%RUN%\host.txt" 2>&1
echo Running the benchmark (%MODE%). Progress is written to %RUN%\progress.txt
docker run --rm --name %NAME% --gpus=all -e NVIDIA_DRIVER_CAPABILITIES=all -e MODE=%MODE% --entrypoint bash -v "%CD%\kit:/kit:ro" -v "%CD%\%RUN%:/out" -v "%HQ%\src:/src:ro" -v "%HQ%\narration.wav:/in/narration.wav:ro" %IMG% /kit/run.sh > "%RUN%\console.txt" 2>&1
echo Docker exit code %ERRORLEVEL% >> "%RUN%\host.txt"
nvidia-smi --query-gpu=memory.used,temperature.gpu,power.draw --format=csv >> "%RUN%\host.txt" 2>&1
echo Finished %DATE% %TIME% >> "%RUN%\host.txt"
echo.
echo Finished. Results are in %RUN%
if "%MODE%"=="dry" echo Tell Claude "dry run done".
if not "%MODE%"=="dry" echo Tell Claude "benchmark done".
goto end

:nokit
echo The kit folder is missing next to this file. Nothing was run.
goto end
:nosrc
echo The source folder %HQ%\src was not found. Nothing was run.
goto end
:nodocker
echo Docker Desktop is not running. Open it, wait until it says it is running, then start this again. Nothing was run.
goto end
:noimage
echo The video tool image is not on this PC. Run preflight.cmd first. Nothing was run.
goto end
:already
echo A benchmark is already running. To stop it, double-click stop_benchmark.cmd. Nothing new was started.
goto end
:missed
echo The PC was not awake at 2:00 am, so the benchmark did not run. Nothing was run.
if not exist results mkdir results
echo Missed the 2 am window %DATE% %TIME% >> results\overnight_missed.txt
goto end
:end
echo.
pause
