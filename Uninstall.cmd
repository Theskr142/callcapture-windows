@echo off
setlocal
set "CALLCAPTURE_REMOVE_HOME=%~dp0."
set "CALLCAPTURE_REMOVE_SCRIPT=%~dp0setup_callcapture.py"
cd /d "%TEMP%"
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3.12 -I "%CALLCAPTURE_REMOVE_SCRIPT%" remove --home "%CALLCAPTURE_REMOVE_HOME%"
) else (
    python -I "%CALLCAPTURE_REMOVE_SCRIPT%" remove --home "%CALLCAPTURE_REMOVE_HOME%"
)
if errorlevel 1 pause
