@echo off
setlocal
cd /d "%~dp0"

REM Double-click or: start.bat
REM Optional: start.bat -Dev

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set EXITCODE=%ERRORLEVEL%
if %EXITCODE% neq 0 (
  echo.
  echo Butler exited with code %EXITCODE%.
  pause
)
exit /b %EXITCODE%
