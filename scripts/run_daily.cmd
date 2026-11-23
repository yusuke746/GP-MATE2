@echo off
rem Daily launcher for Windows Task Scheduler (07:05 JST, after the XM D1 rollover).
rem Register once from an elevated or normal prompt:
rem   schtasks /Create /TN "GP-MATE2 daily" /TR "\"C:\Users\user\openHands-test\GP-MATE2\scripts\run_daily.cmd\"" /SC DAILY /ST 07:05 /F
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ==== %date% %time% >> logs\task.log
".venv\Scripts\python.exe" scripts\run_daily.py >> logs\task.log 2>&1
