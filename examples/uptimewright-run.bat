@echo off
setlocal
py -3 -m uptimewright check -c "%~dp0uptimewright.json"
if errorlevel 1 exit /b 1
py -3 -m uptimewright build -c "%~dp0uptimewright.json"
