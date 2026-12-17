@echo off
REM ---------------------------------------------------------------------------
REM  Makes the zip to set up (or update) the StakBridge licence server.
REM
REM  It asks which version to pack:
REM    1 = Version 1  (git branch main)
REM    2 = Version 2  (git branch v2)
REM  and packs that version's committed files, whichever branch is open now.
REM  The server builds the customers' StakBridge.exe from these files, so the
REM  version chosen here is the version your customers get.
REM
REM  Output:  server_package\StakBridgeServer-v1.zip  (or -v2.zip)
REM           server_package\StakBridgeServer\        (the same, unzipped)
REM
REM  Added on top of the git files: email_defaults.env (the mailbox settings,
REM  never in git), VERSION.txt and START_HERE.txt.
REM  Never in the package: this PC's StakBridge data (data\, data_fake\ with
REM  the MetaTrader passwords), the server's own database, logins, keys and
REM  server_settings.env, .venv, caches and the automated tests.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"
REM Started from a PowerShell 7 window, Windows PowerShell inherits PS7's module path, cannot load
REM Expand-Archive/Compress-Archive and the package came out empty. Let it use its own defaults.
set "PSModulePath="

where git >nul 2>&1
if errorlevel 1 (
    echo Git is not installed or not on PATH. Install it from https://git-scm.com and try again.
    pause
    exit /b 1
)

echo.
echo Which version do you want to put on the server?
echo   1 = Version 1  - branch main: client accounts with MetaTrader on the same PC
echo   2 = Version 2  - branch v2:   adds client accounts through the StakBridge EA
echo.
set "CHOICE="
set /p "CHOICE=Type 1 or 2 and press Enter [1]: "
if "%CHOICE%"=="" set "CHOICE=1"
set "BRANCH="
if "%CHOICE%"=="1" (
    set "BRANCH=main"
    set "VER=v1"
    set "VERNAME=Version 1"
)
if "%CHOICE%"=="2" (
    set "BRANCH=v2"
    set "VER=v2"
    set "VERNAME=Version 2"
)
if not defined BRANCH (
    echo Please type 1 or 2.
    pause
    exit /b 1
)

git rev-parse --verify --quiet %BRANCH% >nul
if errorlevel 1 (
    echo The git branch "%BRANCH%" does not exist here.
    pause
    exit /b 1
)
for /f %%C in ('git rev-parse --short %BRANCH%') do set "COMMIT=%%C"
for /f %%C in ('git log -1 --format^=%%cs %BRANCH%') do set "COMMIT_DATE=%%C"
set "CURRENT="
for /f %%B in ('git branch --show-current') do set "CURRENT=%%B"
if /i "%CURRENT%"=="%BRANCH%" (
    git diff --quiet HEAD
    if errorlevel 1 echo NOTE: %BRANCH% has changes that are not committed yet. The package has only the committed work.
)

set "PKG=%~dp0server_package"
set "OUT=%PKG%\StakBridgeServer"
set "ZIP=%PKG%\StakBridgeServer-%VER%.zip"
if exist "%PKG%" rmdir /s /q "%PKG%"
if exist "%OUT%" (
    echo The old server_package folder could not be deleted. Close any window or program
    echo that has it open, then run this again.
    pause
    exit /b 1
)
if not exist "%PKG%" mkdir "%PKG%"

echo.
echo Packing %VERNAME% (branch %BRANCH%, commit %COMMIT% of %COMMIT_DATE%) ...
git archive --format=zip -o "%PKG%\source.zip" %BRANCH%
if errorlevel 1 goto :failed
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%PKG%\source.zip' -DestinationPath '%OUT%' -Force"
if errorlevel 1 goto :failed
del "%PKG%\source.zip"
for %%F in (superadmin_panel\app.py stakbridge\copier.py setup_server.ps1 start_server.bat requirements-server.txt) do (
    if not exist "%OUT%\%%F" (
        echo The unpacked files are incomplete: %%F is missing.
        goto :failed
    )
)

REM Only used for testing on this PC, not on the server.
if exist "%OUT%\tests" rmdir /s /q "%OUT%\tests"
for %%F in (pytest.ini run_tests.bat run_demo.bat admin.md) do if exist "%OUT%\%%F" del "%OUT%\%%F"

REM The mailbox settings are not in git (they hold the password), so they are added here.
if exist "email_defaults.env" (
    copy /y "email_defaults.env" "%OUT%\" >nul
) else (
    echo WARNING: email_defaults.env is missing in this folder. setup_server.bat will ask for the email settings.
)

REM The helper that carries the server's data over from the old folder on an update.
REM Copied from this folder so it is in the package even before it is committed.
if exist "copy_server_data.bat" copy /y "copy_server_data.bat" "%OUT%\" >nul

> "%OUT%\VERSION.txt" (
    echo StakBridge server package
    echo %VERNAME%  - git branch %BRANCH%, commit %COMMIT% of %COMMIT_DATE%
    echo Packed on %DATE% %TIME%
)

> "%OUT%\START_HERE.txt" (
    echo StakBridge licence server - %VERNAME% - see SERVER_SETUP.md for the full guide
    echo.
    echo FIRST TIME on a new server:
    echo   1. Install Python 3.12 from python.org and tick "Add python.exe to PATH".
    echo   2. Put this StakBridgeServer folder where it should live, e.g. C:\StakBridgeServer
    echo   3. Right-click setup_server.bat - Run as administrator. Answer the questions:
    echo        SuperAdmin login, port, public address. The email settings come from
    echo        email_defaults.env: answer y to "Keep these email settings?".
    echo   4. Open the port in your VPS provider's firewall too.
    echo   5. Open http://YOUR_IP:PORT, sign in, Settings - Send Test Email.
    echo.
    echo UPDATING a server that already runs ^(example folder C:\StakBridgeServer^):
    echo   1. In the OLD folder: double-click stop_server.bat.
    echo   2. Rename the old folder to C:\StakBridgeServer_old
    echo      ^(keep the SAME path for the new one: the boot task points at it^).
    echo   3. Unzip this package and put its StakBridgeServer folder at C:\StakBridgeServer
    echo   4. In the NEW folder: double-click copy_server_data.bat, press Enter.
    echo      It copies the server's own data from C:\StakBridgeServer_old:
    echo        server_settings.env, superadmin_panel\superadmin.db,
    echo        superadmin_panel\keys\, superadmin_panel\superadmin_config.json,
    echo        superadmin_panel\flask_secret_key.txt, superadmin_panel\built_exes\,
    echo        superadmin_panel\log_uploads\, caddy\ and logs\
    echo   5. In the NEW folder: right-click setup_server.bat - Run as administrator.
    echo      Answer y to keep the login, the settings and the email settings.
    echo      It rebuilds .venv, installs packages and starts the server.
    echo   6. Open the panel, sign in, check your customers are all there.
    echo   7. Settings - Rebuild Trial EXE; rebuild each customer's EXE ^(Build EXE^).
    echo   8. Keep C:\StakBridgeServer_old until all is checked, then delete it.
    echo.
    echo Version 2 note: the server works the same. The difference is in the StakBridge.exe
    echo it builds: v2 EXEs can also take client accounts through the StakBridge EA.
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%OUT%' -DestinationPath '%ZIP%' -Force"
if errorlevel 1 (
    echo WARNING - could not create the zip. The folder server_package\StakBridgeServer is ready to copy.
)

echo.
echo ============================================================
echo  Ready: server_package\StakBridgeServer-%VER%.zip
echo         %VERNAME%, branch %BRANCH%, commit %COMMIT%
echo ============================================================
echo  Copy the zip to the server, unzip it, then follow START_HERE.txt
echo  inside it: setup_server.bat the first time, restart_server.bat
echo  when updating.
echo.
if not defined SB_QUIET explorer "%PKG%"
pause
exit /b 0

:failed
echo.
echo FAILED - the package could not be made. Nothing was copied.
pause
exit /b 1
