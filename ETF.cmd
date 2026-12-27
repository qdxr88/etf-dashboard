@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" etf_dashboard.py
) else (
  python etf_dashboard.py
)
if errorlevel 1 pause
