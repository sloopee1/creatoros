@echo off
rem CreatorOS third rented test: sends test material from this PC to the rented machine.
rem Sends: 120 still frames, the EP02 narration lines, and the six EP02 source clips.
rem It installs nothing and changes no settings. Close the window to cancel at any time.
setlocal enabledelayedexpansion
cd /d "%~dp0"
set "LOG=send_log.txt"
set "VO=C:\Users\hamda\Ecom\Claude\HQ\tvclips\dexter-ep02\vo"
set "SRC=C:\Users\hamda\Ecom\Claude\HQ\tvclips\dexter-ep02\src"
del /q pod_target.txt send_done.txt "%LOG%" 2>nul
echo started %date% %time%> sender_waiting.txt
echo.
echo  Waiting for the rented machine. Leave this window open.
echo  Nothing is sent until Claude starts the machine. Gives up after 40 minutes.
echo.
set /a n=0
:wait
if exist pod_target.txt goto go
set /a n+=1
if %n% geq 480 (
  echo gave up waiting %date% %time%>> "%LOG%"
  del /q sender_waiting.txt 2>nul
  echo  No machine was started. Nothing was sent. You can close this window.
  pause
  exit /b 1
)
timeout /t 5 /nobreak >nul
goto wait
:go
timeout /t 2 /nobreak >nul
(set /p B1= & set /p B2=) < pod_target.txt
set "BASE="
curl.exe -s -m 10 "%B1%/ping" | findstr /b "ok" >nul && set "BASE=%B1%"
if not defined BASE if defined B2 curl.exe -s -m 15 "%B2%/ping" | findstr /b "ok" >nul && set "BASE=%B2%" && set "SMALLONLY=1"
if not defined BASE (
  echo unreachable %date% %time%>> "%LOG%"
  echo failed> send_done.txt
  echo  Could not reach the rented machine. Nothing was sent.
  pause
  exit /b 1
)
echo route %BASE:~0,28%... %date% %time%>> "%LOG%"
set "FMT=%%{http_code} %%{size_upload} bytes %%{time_total} s %%{speed_upload} B/s\n"
echo  Sending frames...
tar -cf "%TEMP%\cos_frames.tar" -C e_eval frames
call :send "%TEMP%\cos_frames.tar" frames.tar
echo  Sending narration...
tar -cf "%TEMP%\cos_vo.tar" -C "%VO%" lines
call :send "%TEMP%\cos_vo.tar" vo.tar
del /q "%TEMP%\cos_frames.tar" "%TEMP%\cos_vo.tar" 2>nul
echo small_done %date% %time%>> "%LOG%"
if defined SMALLONLY goto finish
for %%F in (Jz8qNqaXaB0 icIeSIeBU_c cXuxz9gMpuQ -iXhCOpxops Yg6C8FM8cS0 v6Z-a47DkD4) do (
  echo  Sending clip %%F ...
  call :send "%SRC%\%%F.mp4" "%%F.mp4"
)
:finish
echo all_done %date% %time%>> "%LOG%"
echo done> send_done.txt
del /q sender_waiting.txt pod_target.txt 2>nul
echo.
echo  Finished. You can close this window.
timeout /t 20 >nul
exit /b 0
:send
echo %~2 start %time%>> "%LOG%"
curl.exe -sS --fail --retry 2 --retry-delay 3 -o nul -w "%~2 %FMT%" -T "%~1" "%BASE%/put/%~2" >> "%LOG%" 2>&1
if errorlevel 1 echo %~2 FAILED>> "%LOG%"
exit /b 0
