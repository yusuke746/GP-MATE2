@echo off
rem Intraday watcher (loop). Registered 2026-11-26 from an ADMIN PowerShell (ONLOGON needs elevation):
rem   schtasks /Create /TN "GP-MATE2 watch" /TR C:\Users\user\openHands-test\GP-MATE2\scripts\watch.cmd /SC ONLOGON /RU $env:USERNAME /F
rem Restart after editing .env or the code: schtasks /End /TN "GP-MATE2 watch" ; schtasks /Run /TN "GP-MATE2 watch"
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
