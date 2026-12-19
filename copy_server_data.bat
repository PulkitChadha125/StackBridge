@echo off
REM ---------------------------------------------------------------------------
REM  Copies the licence server's own data from the OLD server folder into this
REM  (new) one, after an update. Run it from the NEW folder.
REM
REM  Usage:  copy_server_data.bat  [old folder]
REM          Without an argument it asks; Enter = the newest backup made here by
REM          backup_server.bat, otherwise this folder's name + "_old",
REM          e.g. C:\StakBridgeServer_old next to C:\StakBridgeServer.
REM
REM  What it copies (nothing else - the program files stay the new ones):
REM    server_settings.env                     settings, email password
REM    superadmin_panel\superadmin.db*         all customers, trials, PCs
REM    superadmin_panel\keys\                  licence signing keys (VITAL)
REM    superadmin_panel\superadmin_config.json SuperAdmin login
REM    superadmin_panel\flask_secret_key.txt   keeps panel sign-ins valid
REM    superadmin_panel\built_exes\            customers' built EXEs
REM    superadmin_panel\log_uploads\           logs customers sent you
REM    caddy\                                  HTTPS proxy + its certificate
REM    logs\                                   server logs (history only)
REM
REM  Stop the old server first (stop_server.bat in the old folder), so the
REM  database is not in use while it is copied.
REM ---------------------------------------------------------------------------
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "NEW=%~dp0"
if "%NEW:~-1%"=="\" set "NEW=%NEW:~0,-1%"

set "OLD=%~1"
if not defined OLD (
    set "DEFAULT=%NEW%_old"
    if exist "%NEW%\LAST_BACKUP.txt" set /p DEFAULT=<"%NEW%\LAST_BACKUP.txt"
    echo.
    echo Copy the server data FROM which old folder?
    set /p "OLD=Old folder [!DEFAULT!]: "
    if not defined OLD set "OLD=!DEFAULT!"
)
if "%OLD:~-1%"=="\" set "OLD=%OLD:~0,-1%"

if /i "%OLD%"=="%NEW%" (
    echo The old folder cannot be this folder.
    goto :fail
)
if not exist "%OLD%\superadmin_panel\" (
    echo "%OLD%" does not look like a StakBridge server folder - no superadmin_panel inside.
    goto :fail
)
if not exist "%OLD%\superadmin_panel\keys\" (
    echo WARNING: "%OLD%\superadmin_panel\keys" is missing. Without the keys every customer EXE must be rebuilt.
    set /p "GO=Continue anyway? (y/N): "
    if /i not "!GO!"=="y" goto :fail
)

REM Only this server counts (old or new folder), not another product's panel on the same PC.
set "PSModulePath="
powershell -NoProfile -Command "$d=@(($env:OLD+'\'),($env:NEW+'\')); if (Get-CimInstance Win32_Process -Filter \"Name='waitress-serve.exe'\" | Where-Object { $p=$_.ExecutablePath; -not $p -or ($d | Where-Object { $p.StartsWith($_, 'OrdinalIgnoreCase') }) }) { exit 1 }"
if errorlevel 1 (
    echo The licence server is still running. Run stop_server.bat first, then run this again.
    goto :fail
)

echo.
echo Copying from: %OLD%
echo           to: %NEW%
echo.
set "ERR=0"

for %%F in (server_settings.env superadmin_panel\superadmin_config.json superadmin_panel\flask_secret_key.txt) do (
    if exist "%OLD%\%%F" (
        copy /y "%OLD%\%%F" "%NEW%\%%F" >nul || set "ERR=1"
        echo   file   %%F
    ) else (
        echo   ----   %%F  ^(not in the old folder, skipped^)
    )
)

REM A leftover -wal/-shm of this folder's database must not be mixed with the copied one.
if exist "%OLD%\superadmin_panel\superadmin.db" del /q "%NEW%\superadmin_panel\superadmin.db-wal" "%NEW%\superadmin_panel\superadmin.db-shm" 2>nul
set "FOUND_DB="
for %%F in ("%OLD%\superadmin_panel\*.db*") do (
    copy /y "%%F" "%NEW%\superadmin_panel\" >nul || set "ERR=1"
    echo   file   superadmin_panel\%%~nxF
    set "FOUND_DB=1"
)
if not defined FOUND_DB echo   ----   superadmin_panel\superadmin.db  ^(not in the old folder^)

for %%D in (superadmin_panel\keys superadmin_panel\built_exes superadmin_panel\log_uploads caddy logs) do (
    if exist "%OLD%\%%D\" (
        robocopy "%OLD%\%%D" "%NEW%\%%D" /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS /NP >nul
        if errorlevel 8 (set "ERR=1" & echo   FAIL   %%D\) else echo   folder %%D\
    ) else (
        echo   ----   %%D\  ^(not in the old folder, skipped^)
    )
)

echo.
if "%ERR%"=="1" (
    echo Something could not be copied - see above. Fix it before starting the server.
    goto :fail
)
echo Done. Next: right-click setup_server.bat - Run as administrator, and answer
echo "y" to keep the existing login and settings. It rebuilds .venv and starts the server.
echo Keep "%OLD%" until the new server is checked, then you can delete it.
echo.
pause
exit /b 0

:fail
echo.
pause
exit /b 1
