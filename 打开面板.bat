@echo off
setlocal
set "PANEL=C:\Users\贾毅然\Desktop\毕业设计\控制资料\motor_panel\"
set "PY=C:\Users\贾毅然\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%PY%" set "PY=python"
set "BROWSER="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
netstat -ano | findstr ":8080" | findstr "LISTENING" >nul
if not errorlevel 1 goto open
powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath '%PY%' -ArgumentList '%PANEL%server.py','--no-browser' -WindowStyle Hidden"
ping -n 4 127.0.0.1 >nul
:open
if defined BROWSER (start "" "%BROWSER%" --app=http://127.0.0.1:8080 --window-size=1200,820) else (start "" http://127.0.0.1:8080)
