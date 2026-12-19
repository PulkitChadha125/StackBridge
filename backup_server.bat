@echo off
REM ---------------------------------------------------------------------------
REM  Backs up this licence server before an update. Put this file in the server
REM  folder (next to start_server.bat) and double-click it.
REM
REM  1. Stops this server, so the database is complete and not in use.
REM  2. Copies the whole folder (customers, expiry dates, keys, login, settings,
REM     built EXEs and the program files, without .venv) to a new folder NEXT TO it:
REM     StakBridge_BACKUP_date_time
REM  3. Opens the copied database, compares it with the original and lists the
REM     customers with their expiry dates (also saved as CUSTOMERS.txt).
REM
REM  It changes nothing in the server folder except LAST_BACKUP.txt, which tells
REM  copy_server_data.bat where the newest backup is. The backup holds passwords
REM  and licence keys: keep it private.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"
set "PSModulePath="
set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"

REM SB_TEST=1 is only for trying this out on a PC without the server installed.
if defined SB_TEST goto :elevated
net session >nul 2>&1
if not errorlevel 1 goto :elevated
echo Requesting administrator privileges...
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b
:elevated

if not exist "%SRC%\superadmin_panel\superadmin.db" (
    echo superadmin_panel\superadmin.db is not here. Put this file in the folder of the running
    echo server, next to start_server.bat, and run it again.
    goto :fail
)

echo Stopping the licence server ...
if not defined SB_TEST powershell -NoProfile -ExecutionPolicy Bypass -File "%SRC%\setup_server.ps1" -Action Stop
powershell -NoProfile -Command "$s=$env:SRC+'\'; if (Get-CimInstance Win32_Process -Filter \"Name='waitress-serve.exe'\" | Where-Object { -not $_.ExecutablePath -or $_.ExecutablePath.StartsWith($s, 'OrdinalIgnoreCase') }) { exit 1 }"
if errorlevel 1 (
    echo The server is still running. Run stop_server.bat, then run this again.
    goto :fail
)

for /f %%D in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HHmmss"') do set "STAMP=%%D"
for %%P in ("%SRC%\..") do set "DEST=%%~fP\StakBridge_BACKUP_%STAMP%"
if exist "%DEST%" (
    echo "%DEST%" already exists.
    goto :fail
)

echo.
echo Copying to: %DEST%
robocopy "%SRC%" "%DEST%" /E /COPY:DAT /R:2 /W:2 /XD "%SRC%\.venv" "%SRC%\build" "%SRC%\dist" __pycache__ /NFL /NDL /NJH /NJS /NP
if errorlevel 8 (
    echo Some files could not be copied - see above.
    goto :fail
)

set "PY=%SRC%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "PYTHONIOENCODING=utf-8"
echo.
echo Customers in the backup:
"%PY%" -c "import sqlite3,sys; a,b=[sqlite3.connect(p) for p in sys.argv[1:3]]; q='SELECT name, username, expiry_date, status FROM admins ORDER BY name'; x=a.execute(q).fetchall(); y=b.execute(q).fetchall(); good=x==y and b.execute('PRAGMA quick_check').fetchone()[0]=='ok'; print(*['  '+' | '.join(map(str,r)) for r in y], sep='\n'); print('Total:', len(y), 'customers'); sys.exit(0 if good else 1)" "%SRC%\superadmin_panel\superadmin.db" "%DEST%\superadmin_panel\superadmin.db" > "%DEST%\CUSTOMERS.txt"
if errorlevel 1 (
    type "%DEST%\CUSTOMERS.txt"
    echo The copied database does not match the original.
    goto :fail
)
type "%DEST%\CUSTOMERS.txt"
if not exist "%DEST%\superadmin_panel\keys\license_signing_private.pem" (
    echo The licence keys ^(superadmin_panel\keys^) are missing in the backup.
    goto :fail
)
> "%SRC%\LAST_BACKUP.txt" echo %DEST%

echo.
echo ============================================================
echo  BACKUP OK - %DEST%
echo ============================================================
echo  The server is stopped now. Next:
echo    1. Paste the new version's files over this folder, replace all.
echo    2. Double-click copy_server_data.bat and press Enter.
echo    3. Right-click setup_server.bat - Run as administrator.
echo  Not updating after all? Run restart_server.bat.
echo.
pause
exit /b 0

:fail
echo.
echo BACKUP NOT DONE - do not update yet. restart_server.bat starts the server again.
echo.
pause
exit /b 1
