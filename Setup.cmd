@echo off
setlocal
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3.12 -I "%~dp0setup_callcapture.py" %*
) else (
    python -I "%~dp0setup_callcapture.py" %*
)
if errorlevel 1 (
    echo.
    echo Setup did not finish. Install 64-bit Python 3.12 with Tcl/Tk and pip from python.org.
    echo For other setup errors see the message above and README.md.
    if "%~1"=="" pause
    exit /b 1
)
