@echo off
setlocal
start "" "%~dp0venv\Scripts\pythonw.exe" "%~dp0app\main.py" --home "%~dp0."
