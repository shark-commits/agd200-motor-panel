@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found in PATH.
  pause
  exit /b 1
)
echo Starting AGD200 panel...
python server.py
echo.
echo Panel stopped.
pause
