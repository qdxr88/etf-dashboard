@echo off
cd /d "%~dp0"
python etf_dashboard.py
if errorlevel 1 pause
