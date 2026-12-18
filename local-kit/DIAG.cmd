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
echo.
echo === sign-in service, errors only ===
docker compose logs --no-color --tail 200 id ^| findstr /i "error fatal panic"
) > diag.txt 2>&1
echo Done. Tell Claude diag.txt is ready.
pause
