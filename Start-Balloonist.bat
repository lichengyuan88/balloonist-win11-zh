@echo off
chcp 65001 >nul
title Balloonist - Local Service (close this window to stop)
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist "%~dp0python\python.exe" (
    echo [ERROR] python\python.exe was not found.
    echo Please extract the whole zip first, do not run it inside the zip,
    echo and check that antivirus software did not quarantine python.exe.
    pause
    exit /b 1
)
if not exist "%~dp0launcher.py" (
    echo [ERROR] launcher.py was not found. Please extract the whole zip again.
    pause
    exit /b 1
)
"%~dp0python\python.exe" -X utf8 "%~dp0launcher.py"
set EXITCODE=%ERRORLEVEL%
if not "%EXITCODE%"=="0" (
    echo.
    echo Balloonist exited with code %EXITCODE%.
    echo See the log files in the data\logs folder for details.
    pause
)
exit /b %EXITCODE%
