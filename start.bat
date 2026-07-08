@echo off
title Momentum Scanner
cd /d "%~dp0"

if exist "venv\Scripts\activate.bat" call "venv\Scripts\activate.bat"

echo Starting scanner at http://127.0.0.1:5000
echo Keep this window open. Press Ctrl+C to stop.
echo.

start "" http://127.0.0.1:5000
python app.py

pause
