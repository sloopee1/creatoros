@echo off
cd /d "%~dp0"
echo Collecting CreatorOS status into diag.txt ...
(echo === containers ===
docker compose ps -a
echo.
echo === app log ===
docker compose logs --no-color --tail 120 app
echo.
echo === db log ===
docker compose logs --no-color --tail 30 db
) > diag.txt 2>&1
echo. >> diag.txt
echo === sign-in service: requests and errors, links removed === >> diag.txt
docker compose logs --no-color --tail 300 id 2>&1 | findstr /i /v "token= code= login-code one-time" | findstr /i "error warn status= 40 50 denied forbidden not allowed" >> diag.txt
echo Done. Tell Claude diag.txt is ready.
pause
