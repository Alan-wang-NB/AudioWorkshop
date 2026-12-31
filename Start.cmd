@echo off
setlocal
cd /d "%~dp0"
if exist "runtime\python.exe" (
  "runtime\python.exe" -B -X utf8 src\backend\app.py --open
) else (
  where py >nul 2>&1
  if errorlevel 1 (
    python -B -X utf8 src\backend\app.py --open
  ) else (
    py -3 -B -X utf8 src\backend\app.py --open
  )
)
if errorlevel 1 (
  echo AudioWorkshop needs Python 3.11+ and FFmpeg. Please see README.md.
  pause
)
