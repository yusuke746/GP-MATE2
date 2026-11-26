@echo off
rem Intraday watcher (loop). Register once so it starts at logon and restarts if it dies:
rem   schtasks /Create /TN "GP-MATE2 watch" /TR "\"C:\Users\user\openHands-test\GP-MATE2\scripts\watch.cmd\"" /SC ONLOGON /F
rem Check that only one instance runs: tasklist /FI "WINDOWTITLE eq GP-MATE2 watch"
cd /d "%~dp0.."
if not exist logs mkdir logs
title GP-MATE2 watch
set PYTHONIOENCODING=utf-8
:loop
echo ==== %date% %time% watch start >> logs\watch_task.log
".venv\Scripts\python.exe" scripts\watch.py >> logs\watch_task.log 2>&1
echo ==== %date% %time% watch exited %errorlevel%, restarting in 60 s >> logs\watch_task.log
timeout /t 60 /nobreak > nul
goto loop
