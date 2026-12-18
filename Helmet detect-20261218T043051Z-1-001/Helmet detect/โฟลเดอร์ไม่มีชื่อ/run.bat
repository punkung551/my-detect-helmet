@echo off
cd /d "%~dp0"
echo Starting Smart Traffic AI Web Monitor...
py server.py
if errorlevel 1 pause
