@echo off
rem CreatorOS third rented test: saves the raw test outputs from the rented machine to this PC.
rem It only downloads one file into the results folder. It installs nothing.
setlocal
cd /d "%~dp0"
if not exist results\session3 mkdir results\session3
del /q pod_results_url.txt 2>nul
echo started %date% %time%> fetcher_waiting.txt
echo.
echo  Waiting for the test results. Leave this window open. Gives up after 2 hours.
set /a n=0
:wait
if exist pod_results_url.txt goto go
set /a n+=1
if %n% geq 1440 (del /q fetcher_waiting.txt 2>nul & echo  Nothing to fetch. & pause & exit /b 1)
timeout /t 5 /nobreak >nul
goto wait
:go
timeout /t 2 /nobreak >nul
set /p U=<pod_results_url.txt
curl.exe -sS --fail --retry 3 -o results\session3\session3_results.tgz "%U%"
if errorlevel 1 (echo failed> results\session3\fetch_status.txt) else (echo ok %date% %time%> results\session3\fetch_status.txt)
del /q fetcher_waiting.txt pod_results_url.txt 2>nul
echo  Finished. You can close this window.
timeout /t 15 >nul
